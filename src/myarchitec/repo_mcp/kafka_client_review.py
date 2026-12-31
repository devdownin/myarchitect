"""Analyse critique du paramétrage des clients Kafka : pour chaque client, ce qui tient, ce qui expose, et quoi changer.

Chaque règle porte sur des réglages lus par ``kafka_clients`` et dit d'où vient sa conclusion :

- un réglage **écrit** est jugé pour ce qu'il est ;
- le **défaut d'une variable** (``${ACKS:1}``) est jugé, avec la réserve que l'environnement peut le remplacer ;
- un **défaut de bibliothèque** est jugé aussi, parce que ne rien écrire est un choix ; jamais au-delà de « moyenne » ;
- une valeur **inconnue** (variable sans défaut, expression) n'est pas jugée.

Un profil de développement ou de test ne peut porter que des constats d'information.
"""

from __future__ import annotations

from collections.abc import Callable
import re
from typing import Any

from .kafka_clients import ADMIN, COMMON, CONSUMER, JAVA, KAFKAJS, LIBRDKAFKA, PRODUCER, QUARKUS, ROLE_LABELS, SPRING, STREAMS

SEVERITIES = ("élevée", "moyenne", "info")
_DEV_PROFILE_RE = re.compile(r"(?:^|[,._-])(?:dev|develop|development|local|localhost|test|tests|it|docker|ci|demo|sandbox)(?:$|[,._-])", re.I)
_LOCAL_BROKER_RE = re.compile(r"^(?:localhost|127\.0\.0\.1|host\.docker\.internal|\[?::1\]?)(?::\d+)?$", re.I)
NOTE = (
    "Lecture statique : une variable d'environnement, un serveur de configuration ou une bibliothèque interne peut changer ces valeurs. "
    "Une valeur par défaut est celle de la bibliothèque quand rien n'est écrit dans le dépôt."
)


class _View:
    """Les valeurs effectives d'un client, et ce que chacune vaut comme preuve."""

    def __init__(self, client: dict[str, Any]) -> None:
        self.client = client
        self.role, self.library, self.profile = client["role"], client["library"], client["profile"]
        self.written = {s["key"]: s for s in client["settings"]}
        self.defaults = {d["key"]: d["value"] for d in client["defaults"]}
        self.java = self.library in (JAVA, SPRING, QUARKUS)

    def get(self, key: str) -> str | None:
        s = self.written.get(key)
        return s["value"] if s else self.defaults.get(key)

    def num(self, key: str) -> int | None:
        value = self.get(key)
        return int(value) if value is not None and re.fullmatch(r"-?\d+", value) else None

    def has(self, key: str) -> bool:
        return key in self.written

    def shown(self, key: str) -> str:
        """``acks=1``, ou ``acks=1 (défaut de librdkafka)``."""
        s = self.written.get(key)
        if s:
            return f"{key}={s['shown']}"
        return f"{key}={self.defaults.get(key, '?')} (défaut)"


_Hit = tuple[str, tuple[str, ...], str, str, str]  # gravité, réglages en cause, constat, risque, recommandation


class _Context:
    """Ce qu'une règle doit savoir des autres clients du service."""

    def __init__(self, clients: list[dict[str, Any]]) -> None:
        self.transactional: set[str] = set()
        for c in clients:
            v = _View(c)
            if v.has("transactional.id") or (v.get("processing.guarantee") or "").startswith("exactly_once"):
                self.transactional.add(c["service"])


# --- Producteur ----------------------------------------------------------------------------------


def _acks(v: _View, _: _Context) -> _Hit | None:
    acks = v.get("acks")
    if acks == "0":
        return ("élevée", ("acks",), f"{v.shown('acks')} : le producteur n'attend aucune confirmation.",
                "Un message perdu par le réseau ou le broker n'est jamais signalé à l'application.",
                "acks=all, avec min.insync.replicas=2 sur les topics. Garder 0 seulement pour des données jetables.")
    if acks == "1":
        extra = " Cette valeur coupe aussi l'idempotence, sans erreur au démarrage." if v.java and not v.has("enable.idempotence") else ""
        return ("moyenne", ("acks",), f"{v.shown('acks')} : seul le broker leader confirme l'écriture.{extra}",
                "Si le leader tombe avant la copie, le message confirmé est perdu.",
                "acks=all, avec min.insync.replicas=2 et un facteur de réplication de 3 sur les topics.")
    return None


def _idempotence(v: _View, _: _Context) -> _Hit | None:
    idem, acks, flight, retries = v.get("enable.idempotence"), v.get("acks"), v.num("max.in.flight.requests.per.connection"), v.num("retries")
    if idem == "true" and v.has("enable.idempotence") and v.java:
        wrong = [k for k, bad in (("acks", acks in ("0", "1") and (v.has("acks") or v.library == QUARKUS)), ("retries", v.has("retries") and retries == 0),
                                  ("max.in.flight.requests.per.connection", flight is not None and flight > 5)) if bad]
        if wrong:
            return ("élevée", ("enable.idempotence", *wrong), f"enable.idempotence=true est incompatible avec {', '.join(v.shown(k) for k in wrong)}.",
                    "Le client Java refuse cette combinaison : le producteur ne démarre pas (ConfigException).",
                    "acks=all, retries non nul et max.in.flight.requests.per.connection au plus à 5.")
    if v.java and not v.has("enable.idempotence") and idem == "true" and flight is not None and flight > 5 and acks == "all":
        return ("élevée", ("max.in.flight.requests.per.connection",), f"{v.shown('max.in.flight.requests.per.connection')}, alors que l'idempotence est active par défaut.",
                "Depuis Kafka 3.0, le client Java refuse plus de 5 requêtes en vol : le producteur ne démarre pas.",
                "Revenir à 5 au plus, ou assumer enable.idempotence=false.")
    if idem == "false" and acks == "all":
        order = " et peut inverser l'ordre d'une partition" if flight is None or flight > 1 else ""
        return ("moyenne" if v.has("enable.idempotence") else "info", ("enable.idempotence",), f"{v.shown('enable.idempotence')} : l'écriture n'est pas idempotente.",
                f"Une reprise après une coupure réseau crée des doublons{order}.",
                "enable.idempotence=true, sans coût notable avec acks=all.")
    return None


def _retries(v: _View, _: _Context) -> _Hit | None:
    if v.num("retries") != 0 or (v.has("enable.idempotence") and v.get("enable.idempotence") == "true"):
        return None
    return ("moyenne", ("retries",), f"{v.shown('retries')} : aucun nouvel essai.",
            "Une erreur passagère, comme un changement de leader, fait échouer l'envoi.",
            "Retirer ce réglage et borner la durée totale par delivery.timeout.ms.")


def _delivery_timeout(v: _View, _: _Context) -> _Hit | None:
    if not v.java or not v.has("delivery.timeout.ms"):
        return None
    total, request, linger = v.num("delivery.timeout.ms"), v.num("request.timeout.ms"), v.num("linger.ms")
    if total is None or (v.has("request.timeout.ms") and request is None) or (v.has("linger.ms") and linger is None):
        return None
    floor = (30_000 if request is None else request) + (linger or 0)
    if total >= floor:
        return None
    keys = tuple(k for k in ("delivery.timeout.ms", "request.timeout.ms", "linger.ms") if v.has(k))
    return ("élevée", keys, f"delivery.timeout.ms={total} est inférieur à linger.ms + request.timeout.ms ({floor}).",
            "Le client Java refuse cette combinaison : le producteur ne démarre pas (ConfigException).",
            f"Porter delivery.timeout.ms à {floor} au moins, ou réduire request.timeout.ms.")


def _transactional_id(v: _View, _: _Context) -> _Hit | None:
    s = v.written.get("transactional.id")
    if s is None or s["state"] != "written" or v.library == SPRING and v.client["client"].startswith("spring.kafka"):
        return None
    return ("info", ("transactional.id",), f"{v.shown('transactional.id')} : identifiant fixe.",
            "Deux instances avec le même identifiant s'excluent l'une l'autre (ProducerFencedException).",
            "Un identifiant stable et propre à chaque instance, par exemple dérivé du nom du pod d'un StatefulSet.")


def _compression(v: _View, _: _Context) -> _Hit | None:
    if v.get("compression.type") != "none":
        return None
    return ("info", ("compression.type",), f"{v.shown('compression.type')} : les messages partent sans compression.",
            "Plus de réseau et de stockage que nécessaire, surtout pour du JSON.",
            "compression.type=lz4 ou zstd, après une mesure sur des messages réels.")


# --- Consommateur --------------------------------------------------------------------------------


def _auto_commit(v: _View, _: _Context) -> _Hit | None:
    if v.get("enable.auto.commit") != "true":
        return None
    mode = v.get("listener.ack-mode") or ""
    if v.library == SPRING and mode.upper().startswith("MANUAL") and v.has("listener.ack-mode") and v.has("enable.auto.commit"):
        return ("élevée", ("enable.auto.commit", "listener.ack-mode"), f"enable.auto.commit=true avec ack-mode={mode}.",
                "Spring Kafka refuse cette combinaison : le conteneur d'écoute ne démarre pas.",
                "enable.auto.commit=false : le conteneur valide alors les positions lui-même.")
    if v.library == LIBRDKAFKA and v.get("enable.auto.offset.store") == "false":
        return None
    if v.library == KAFKAJS:
        return None  # eachMessage : KafkaJS ne valide qu'un message dont le traitement a réussi.
    if v.library == QUARKUS and v.has("channel.commit-strategy") and v.get("channel.commit-strategy") != "ignore":
        return None
    why = {
        SPRING: "Les positions sont validées par le client, sans tenir compte du résultat du traitement ni du gestionnaire d'erreurs de Spring.",
        QUARKUS: "Les positions sont validées sans tenir compte de l'issue du traitement : un message en échec peut être perdu.",
        LIBRDKAFKA: "Un message est marqué lu dès sa remise à l'application : un arrêt pendant le traitement le perd.",
    }.get(v.library, "Si le traitement est confié à un autre thread, la position peut être validée avant sa fin : un arrêt perd le message.")
    fix = {
        SPRING: "Retirer ce réglage : le conteneur Spring valide après traitement (ack-mode BATCH ou RECORD).",
        QUARKUS: "Retirer ce réglage : la stratégie throttled valide après acquittement.",
        LIBRDKAFKA: "enable.auto.offset.store=false et StoreOffset après traitement, ou enable.auto.commit=false et Commit explicite.",
    }.get(v.library, "enable.auto.commit=false et validation explicite après traitement.")
    return ("moyenne", ("enable.auto.commit",), f"{v.shown('enable.auto.commit')} : les positions sont validées automatiquement.", why, fix)


def _offset_reset(v: _View, _: _Context) -> _Hit | None:
    value = v.get("auto.offset.reset")
    if value == "latest":
        return ("info", ("auto.offset.reset",), f"{v.shown('auto.offset.reset')} : un groupe sans position valide démarre à la fin du topic.",
                "Les messages déjà présents sont ignorés, sans erreur : au premier déploiement, après un renommage du groupe ou l'expiration de ses positions.",
                "earliest avec un traitement idempotent si aucun message ne doit être manqué ; sinon écrire latest pour montrer que c'est voulu.")
    if value in ("none", "error"):
        return ("info", ("auto.offset.reset",), f"{v.shown('auto.offset.reset')} : un groupe sans position valide lève une exception.",
                "Le premier démarrage échoue tant que les positions ne sont pas posées.", "Documenter la pose initiale des positions dans le dossier d'exploitation.")
    return None


def _session(v: _View, _: _Context) -> _Hit | None:
    session, beat = v.num("session.timeout.ms"), v.num("heartbeat.interval.ms")
    if (v.get("group.protocol") or "").lower() == "consumer" or session is None or not (v.has("session.timeout.ms") or v.has("heartbeat.interval.ms")):
        return None
    keys = tuple(k for k in ("session.timeout.ms", "heartbeat.interval.ms") if v.has(k))
    if beat is not None and beat * 3 > session:
        return ("élevée" if beat >= session else "moyenne", keys, f"heartbeat.interval.ms={beat} pour session.timeout.ms={session} : moins de trois battements par session.",
                "Un ou deux battements perdus suffisent à exclure le consommateur et à redistribuer les partitions.",
                "heartbeat.interval.ms au plus au tiers de session.timeout.ms.")
    if session < 6000 and v.has("session.timeout.ms"):
        return ("moyenne", keys, f"{v.shown('session.timeout.ms')}, sous le minimum accepté par défaut par les brokers (6000).",
                "Le broker refuse le consommateur (InvalidSessionTimeoutException), sauf si group.min.session.timeout.ms a été abaissé.",
                "45000, la valeur par défaut depuis Kafka 3.0.")
    return None


def _poll(v: _View, _: _Context) -> _Hit | None:
    interval, records = v.num("max.poll.interval.ms"), v.num("max.poll.records")
    if v.has("max.poll.interval.ms") and interval is not None and interval > 1_800_000:
        return ("info", ("max.poll.interval.ms",), f"{v.shown('max.poll.interval.ms')} : plus de {interval // 60_000} minutes entre deux lectures.",
                "Un traitement bloqué garde ses partitions pendant tout ce temps, et le retard s'accumule sans rééquilibrage.",
                "Réduire max.poll.records ou découper le traitement, puis revenir vers 5 minutes.")
    if v.java and interval and records and (v.has("max.poll.interval.ms") or v.has("max.poll.records")) and interval / records < 100:
        keys = tuple(k for k in ("max.poll.records", "max.poll.interval.ms") if v.has(k))
        return ("info", keys, f"max.poll.records={records} pour max.poll.interval.ms={interval} : {interval / records:.0f} ms par message au plus.",
                "Si un lot dure plus longtemps, le consommateur est exclu du groupe et le lot est relu, parfois en boucle.",
                "Comparer à la durée réelle d'un traitement ; baisser max.poll.records si elle approche cette limite.")
    return None


def _isolation(v: _View, ctx: _Context) -> _Hit | None:
    if v.get("isolation.level") != "read_uncommitted" or v.client["service"] not in ctx.transactional:
        return None
    return ("moyenne", ("isolation.level",), f"{v.shown('isolation.level')}, alors que le service écrit en transaction.",
            "Les messages d'une transaction annulée sont lus comme les autres.", "isolation.level=read_committed sur les lecteurs de topics transactionnels.")


def _instance_id(v: _View, _: _Context) -> _Hit | None:
    s = v.written.get("group.instance.id")
    if s is None or s["state"] != "written":
        return None
    return ("moyenne", ("group.instance.id",), f"{v.shown('group.instance.id')} : identifiant d'instance fixe.",
            "Deux instances avec le même identifiant s'excluent l'une l'autre (FencedInstanceIdException).",
            "Le dériver du nom du pod ou de l'hôte.")


def _deserializer(v: _View, _: _Context) -> _Hit | None:
    if v.library != SPRING or v.client["client"].startswith(("binding", "Spring Cloud Stream")):
        return None
    for key in ("value.deserializer", "key.deserializer"):
        name = v.get(key) or ""
        if v.has(key) and re.search(r"Json|Avro|Protobuf", name) and "ErrorHandling" not in name:
            return ("moyenne", (key,), f"{v.shown(key)} sans ErrorHandlingDeserializer.",
                    "Un message illisible échoue avant d'atteindre le gestionnaire d'erreurs : il est relu sans fin et bloque la partition.",
                    f"ErrorHandlingDeserializer en {key}, qui délègue à {name}, et une file de rejets.")
    return None


def _trusted_packages(v: _View, _: _Context) -> _Hit | None:
    if (v.get("spring.json.trusted.packages") or "") != "*":
        return None
    return ("moyenne", ("spring.json.trusted.packages",), "spring.json.trusted.packages=* : tout type nommé dans l'en-tête du message est accepté.",
            "Un producteur malveillant ou compromis choisit la classe Java instanciée à la lecture.",
            "Lister les paquets des événements, ou fixer le type et désactiver les en-têtes de type.")


def _failure_strategy(v: _View, _: _Context) -> _Hit | None:
    if v.get("channel.failure-strategy") == "ignore":
        return ("moyenne", ("channel.failure-strategy",), "failure-strategy=ignore : un message en échec est journalisé, puis ignoré.",
                "Le message est perdu pour l'application, sans file de rejets.", "failure-strategy=dead-letter-queue, avec une file supervisée.")
    return None


# --- Kafka Streams -------------------------------------------------------------------------------


def _streams_guarantee(v: _View, _: _Context) -> _Hit | None:
    value = v.get("processing.guarantee")
    if value in ("exactly_once", "exactly_once_beta"):
        return ("moyenne", ("processing.guarantee",), f"{v.shown('processing.guarantee')} : valeur dépréciée, retirée de Kafka 4.0.",
                "L'application ne démarrera plus après la montée de version du client.", "processing.guarantee=exactly_once_v2 (brokers 2.5 au moins).")
    if value == "at_least_once":
        return ("info", ("processing.guarantee",), f"{v.shown('processing.guarantee')} : un message peut être traité deux fois après un incident.",
                "Des compteurs ou des sommes peuvent être faussés.", "exactly_once_v2 si les agrégats doivent être exacts.")
    return None


def _streams_replication(v: _View, _: _Context) -> _Hit | None:
    if v.get("replication.factor") != "1":
        return None
    return ("élevée" if v.has("replication.factor") else "moyenne", ("replication.factor",), f"{v.shown('replication.factor')} : les topics internes n'ont qu'une copie.",
            "La perte d'un broker détruit l'état des agrégats et arrête l'application.", "3, ou -1 pour suivre le réglage du broker.")


def _streams_handler(v: _View, _: _Context) -> _Hit | None:
    for key in ("deserialization.exception.handler", "default.deserialization.exception.handler"):
        if "LogAndContinue" in (v.get(key) or ""):
            return ("info", (key,), f"{v.shown(key)} : un message illisible est ignoré.", "La perte ne se voit que dans les journaux.",
                    "Compter ces messages ou les écrire dans une file de rejets, avec une alerte.")
    return None


# --- Tous les clients ------------------------------------------------------------------------------


def _security(v: _View, _: _Context) -> _Hit | None:
    value = v.get("security.protocol")
    if value not in ("PLAINTEXT", "SASL_PLAINTEXT") or v.role == ADMIN and not v.has("security.protocol"):
        return None
    brokers = [b.strip() for b in (v.get("bootstrap.servers") or "").split(",") if b.strip()]
    if value == "SASL_PLAINTEXT":
        return ("élevée", ("security.protocol",), f"{v.shown('security.protocol')} : authentification sans chiffrement.",
                "Les messages circulent en clair ; avec le mécanisme PLAIN, le mot de passe aussi.", "security.protocol=SASL_SSL.")
    if v.has("security.protocol"):
        return ("moyenne", ("security.protocol",), f"{v.shown('security.protocol')} : ni chiffrement ni authentification.",
                "Quiconque atteint le réseau du broker peut lire et écrire les messages.", "security.protocol=SASL_SSL, ou SSL avec certificats clients.")
    if any(k.startswith(("ssl.", "sasl.")) for k in v.written):
        return ("moyenne", ("security.protocol",), "Des réglages ssl.* ou sasl.* sont écrits, mais pas security.protocol.",
                "Le protocole par défaut est PLAINTEXT : ces réglages sont alors ignorés.", "Écrire security.protocol=SASL_SSL ou SSL.")
    if not brokers or all(_LOCAL_BROKER_RE.match(b) for b in brokers) and v.written["bootstrap.servers"]["state"] == "written":
        return None
    return ("info", ("security.protocol",), "Aucun protocole de sécurité n'est écrit : le défaut est PLAINTEXT.",
            "Sans réglage apporté par l'environnement, les échanges ne sont ni chiffrés ni authentifiés.",
            "Écrire security.protocol dans la configuration de production.")


def _tls_check(v: _View, _: _Context) -> _Hit | None:
    s = v.written.get("ssl.endpoint.identification.algorithm")
    if s is not None and s["state"] != "unresolved" and (s["value"] or "").lower() in ("", "none"):
        return ("élevée", ("ssl.endpoint.identification.algorithm",), "ssl.endpoint.identification.algorithm est désactivé : le nom du broker n'est pas vérifié.",
                "Un serveur muni de n'importe quel certificat accepté peut se faire passer pour le broker.", "Retirer ce réglage (https par défaut) et corriger les certificats.")
    if v.get("enable.ssl.certificate.verification") == "false":
        return ("élevée", ("enable.ssl.certificate.verification",), "enable.ssl.certificate.verification=false : le certificat du broker n'est pas vérifié.",
                "Le chiffrement ne protège plus d'une interception.", "Retirer ce réglage et fournir l'autorité par ssl.ca.location.")
    return None


def _secret(v: _View, _: _Context) -> _Hit | None:
    keys = tuple(k for k, s in v.written.items() if s.get("secret_literal"))
    if not keys:
        return None
    return ("élevée", keys, f"Secret écrit en clair dans le dépôt : {', '.join(keys)}.", "Toute personne qui lit le dépôt ou son historique a l'accès au broker.",
            "Renouveler le secret, puis le lire depuis un coffre ou une variable d'environnement.")


def _bootstrap(v: _View, _: _Context) -> _Hit | None:
    s = v.written.get("bootstrap.servers")
    if s is None or s["value"] is None or s["state"] != "written":
        return None
    brokers = [b.strip() for b in s["value"].split(",") if b.strip()]
    # Une variable d'environnement remplace d'elle-même une propriété Spring : `KAFKA_BOOTSTRAP_SERVERS` pour `kafka.bootstrap-servers`.
    if re.search(r"(?:^|/)(?:application|bootstrap)[\w-]*\.(?:ya?ml|properties):", str(s["site"])) and v.library != QUARKUS:
        if brokers and all(_LOCAL_BROKER_RE.match(b) for b in brokers):
            return ("info", ("bootstrap.servers",), f"{v.shown('bootstrap.servers')} : adresse locale par défaut.",
                    "Un déploiement qui oublie de la remplacer cherche un broker sur sa propre machine.",
                    "Vérifier que chaque environnement donne l'adresse, par sa variable d'environnement ou son profil Spring.")
    if brokers and all(_LOCAL_BROKER_RE.match(b) for b in brokers):
        return ("info", ("bootstrap.servers",), f"{v.shown('bootstrap.servers')} : adresse locale, sans variable pour la remplacer.",
                "Un déploiement qui n'écrase pas cette valeur cherche un broker sur sa propre machine.", "Lire l'adresse depuis l'environnement, par exemple ${KAFKA_BOOTSTRAP_SERVERS}.")
    if len(brokers) == 1:
        return ("info", ("bootstrap.servers",), f"{v.shown('bootstrap.servers')} : une seule adresse.",
                "Si ce broker est arrêté, une nouvelle instance ne peut pas démarrer.", "Donner deux ou trois brokers, ou une adresse répartie.")
    return None


def _auto_create(v: _View, _: _Context) -> _Hit | None:
    for key in ("allow.auto.create.topics", "binder.auto-create-topics"):
        if v.has(key) and v.get(key) == "true" or v.library == KAFKAJS and v.get(key) == "true":
            return ("info", (key,), f"{v.shown(key)} : le client peut faire créer un topic absent.",
                    "Une faute de frappe crée un topic avec les réglages par défaut du broker.", "Désactiver, et créer les topics par un déploiement contrôlé.")
    return None


def _auto_register(v: _View, _: _Context) -> _Hit | None:
    if not v.has("auto.register.schemas") or v.get("auto.register.schemas") != "true":
        return None
    return ("info", ("auto.register.schemas",), "auto.register.schemas=true : le producteur publie lui-même ses schémas.",
            "Un schéma non relu peut arriver en production.", "false en production ; publier les schémas depuis la CI.")


_ALL = (PRODUCER, CONSUMER, STREAMS, ADMIN, COMMON)
RULES: tuple[tuple[str, tuple[str, ...], Callable[[_View, _Context], _Hit | None]], ...] = (
    ("KC-ACKS", (PRODUCER,), _acks), ("KC-IDEMPOTENCE", (PRODUCER,), _idempotence), ("KC-RETRIES", (PRODUCER,), _retries),
    ("KC-DELIVERY-TIMEOUT", (PRODUCER,), _delivery_timeout), ("KC-TRANSACTIONAL-ID", (PRODUCER,), _transactional_id),
    ("KC-COMPRESSION", (PRODUCER,), _compression),
    ("KC-AUTO-COMMIT", (CONSUMER,), _auto_commit), ("KC-OFFSET-RESET", (CONSUMER,), _offset_reset), ("KC-SESSION", (CONSUMER,), _session),
    ("KC-POLL", (CONSUMER,), _poll), ("KC-ISOLATION", (CONSUMER,), _isolation), ("KC-INSTANCE-ID", (CONSUMER,), _instance_id),
    ("KC-DESERIALIZER", (CONSUMER,), _deserializer), ("KC-TRUSTED-PACKAGES", (CONSUMER, COMMON), _trusted_packages),
    ("KC-FAILURE-STRATEGY", (CONSUMER,), _failure_strategy),
    ("KC-STREAMS-GUARANTEE", (STREAMS,), _streams_guarantee), ("KC-STREAMS-REPLICATION", (STREAMS,), _streams_replication),
    ("KC-STREAMS-HANDLER", (STREAMS,), _streams_handler),
    ("KC-SECURITY", _ALL, _security), ("KC-TLS", _ALL, _tls_check), ("KC-SECRET", _ALL, _secret), ("KC-BOOTSTRAP", _ALL, _bootstrap),
    ("KC-AUTO-CREATE", _ALL, _auto_create), ("KC-SCHEMAS", (PRODUCER, COMMON), _auto_register),
)

# Ce qu'un réglage écrit a de juste : dit une fois, pour que l'analyse ne soit pas qu'une liste de défauts.
_SOUND: tuple[tuple[str, Callable[[str], bool], str], ...] = (
    ("acks", lambda x: x == "all", "écriture confirmée par tous les réplicas synchronisés"),
    ("enable.idempotence", lambda x: x == "true", "pas de doublon lors des nouveaux essais du producteur"),
    ("compression.type", lambda x: x != "none", "réseau et stockage économisés"),
    ("enable.auto.commit", lambda x: x == "false", "position validée par l'application ou son framework"),
    ("auto.offset.reset", lambda x: x == "earliest", "un nouveau groupe lit tout l'historique disponible"),
    ("isolation.level", lambda x: x == "read_committed", "les transactions annulées ne sont pas lues"),
    ("security.protocol", lambda x: x in ("SSL", "SASL_SSL"), "échanges chiffrés"),
    ("value.deserializer", lambda x: "ErrorHandling" in x, "un message illisible ne bloque pas la partition"),
    ("processing.guarantee", lambda x: x == "exactly_once_v2", "traitement exactement une fois dans Kafka"),
    ("channel.failure-strategy", lambda x: x == "dead-letter-queue", "les échecs partent en file de rejets"),
    ("binding.enable-dlq", lambda x: x == "true", "les échecs partent en file de rejets"),
)


def review_clients(clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Les constats, du plus grave au moins grave. Un même réglage partagé par deux clients donne un seul constat."""
    ctx = _Context(clients)
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for c in clients:
        if not c["settings"] and not c.get("library"):
            _add(merged, c, "KC-UNREAD", ("info", (), "Aucun réglage de ce client n'est écrit dans le dépôt.",
                                          "Son comportement dépend d'une configuration externe ou des valeurs par défaut.",
                                          "Écrire au moins la garantie d'écriture, la validation des positions et la sécurité."), [])
            continue
        v = _View(c)
        for code, roles, rule in RULES:
            if c["role"] not in roles:
                continue
            hit = rule(v, ctx)
            if hit is None:
                continue
            concerned = [v.written[k] for k in hit[1] if k in v.written]
            # Un client de profil ne répète pas les constats du client de base.
            if c["profile"] and not any(s["own"] for s in concerned):
                continue
            _add(merged, c, code, hit, concerned)
        if c.get("replaced_by") and any(s["own"] and s["key"] != "bootstrap.servers" for s in c["settings"]):
            kind = "ProducerFactory" if c["role"] == PRODUCER else "ConsumerFactory"
            _add(merged, c, "KC-IGNORED-CONFIG", (
                "moyenne", (), f"{c['replaced_by']['client']} déclare sa propre {kind} sans reprendre spring.kafka.*.",
                f"Spring Boot n'emploie alors plus {kind} automatique : les réglages spring.kafka du {ROLE_LABELS[c['role']]} peuvent être sans effet.",
                "Construire la fabrique à partir de KafkaProperties, ou supprimer la configuration inutile."), [], [c["replaced_by"]["site"]])
    out = list(merged.values())
    for f in out:
        f["role"] = " et ".join(dict.fromkeys(f.pop("roles")))
        f["client"] = _names(list(dict.fromkeys(f.pop("clients"))))
    out.sort(key=lambda f: (SEVERITIES.index(f["severity"]), f["service"], f["code"], f["client"]))
    return out


def _names(names: list[str]) -> str:
    return ", ".join(names) if len(names) <= 4 else f"{', '.join(names[:3])} et {len(names) - 3} autres"


def _setting_sites(settings: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(site for s in settings for site in (s["site"], *s.get("other_sites", []))))


def _add(merged: dict[tuple[Any, ...], dict[str, Any]], c: dict[str, Any], code: str, hit: _Hit, concerned: list[dict[str, Any]],
         sites: list[str] | None = None) -> None:
    severity, keys, observation, risk, advice = hit
    dev = bool(c["profile"]) and bool(_DEV_PROFILE_RE.search(c["profile"]))
    if dev:
        severity = "info"
    basis = "écrit" if concerned or sites else "défaut"
    if any(s["state"] == "variable_default" for s in concerned):
        basis = "défaut de variable"
        severity = "moyenne" if severity == "élevée" else severity
    sites = sites or _setting_sites(concerned)
    # Même réglage, même ligne, ou même défaut dans le service : un seul constat, qui nomme les clients concernés.
    ident = (code, c["service"], c["profile"], observation, tuple(sites))
    row = merged.setdefault(ident, {
        "code": code, "severity": severity, "service": c["service"], "clients": [], "roles": [], "profile": c["profile"],
        "settings": list(keys), "basis": basis, "observation": observation, "risk": risk, "recommendation": advice, "sites": sites})
    row["clients"].append(c["client"])
    row["roles"].append(ROLE_LABELS[c["role"]])


def sound_settings(client: dict[str, Any]) -> list[str]:
    return [f"{s['key']}={s['value']} : {why}" for s in client["settings"] for key, ok, why in _SOUND
            if s["key"] == key and s["value"] is not None and ok(s["value"])]


def build_client_settings(clients: list[dict[str, Any]]) -> dict[str, Any]:
    findings = review_clients(clients)
    for c in clients:
        c["sound"] = sound_settings(c)
    return {
        "clients": clients, "findings": findings, "note": NOTE,
        "summary": {"clients": len(clients), **{s: sum(1 for f in findings if f["severity"] == s) for s in SEVERITIES}},
    }


# --- Tableaux partagés par tous les rendus ---------------------------------------------------------

SETTINGS_TITLE = "Paramétrage des clients Kafka"
REVIEW_TITLE = "Analyse critique du paramétrage"
SETTINGS_HEADERS = ["Application", "Client", "Réglages écrits", "Valeurs par défaut", "Preuve"]
REVIEW_HEADERS = ["Gravité", "Application", "Client", "Constat", "Risque", "Recommandation"]


def _client_label(c: dict[str, Any]) -> str:
    name = f"{c['client']} ({ROLE_LABELS[c['role']]})" if c["client"] != "non lu" else f"{ROLE_LABELS[c['role']]} (non lu)"
    return name + (f", profil {c['profile']}" if c["profile"] else "")


def _files(sites: list[str]) -> str:
    """``fichier:12, 15`` : les lignes d'un même fichier sont regroupées."""
    lines: dict[str, list[str]] = {}
    for site in sites:
        path, _, line = site.rpartition(":")
        if line not in lines.setdefault(path, []):
            lines[path].append(line)
    return " ; ".join(f"{p}:{', '.join(sorted(ls, key=lambda x: int(x) if x.isdigit() else 0))}" for p, ls in lines.items())


def settings_rows(clients: list[dict[str, Any]], sep: str = " ; ") -> list[list[str]]:
    """``sep`` : un retour à la ligne là où le rendu l'accepte (Word, HTML)."""
    rows = []
    first: dict[str, str] = {}
    for c in clients:
        own = [s for s in c["settings"] if s["own"]]
        written = sep.join(f"{s['key']}={s['shown']}" for s in own) or "aucun réglage lu"
        defaults = "identiques au client sans profil" if c["profile"] else sep.join(f"{d['key']}={d['value']}" for d in c["defaults"]) or "—"
        # Trente clients au même réglage par défaut : la liste s'écrit une fois.
        if len(defaults) > 60 and not c["profile"]:
            if defaults in first:
                defaults = f"comme {first[defaults]}"
            else:
                first[defaults] = _client_label(c)
        rows.append([c["service"], _client_label(c), written, defaults, _files(_setting_sites(own)) or "—"])
    return rows


def review_rows(findings: list[dict[str, Any]]) -> list[list[str]]:
    return [[f["severity"], f["service"], f"{f['client']} ({f['role']})" + (f", profil {f['profile']}" if f["profile"] else ""),
             f["observation"] + (f" [{_files(f['sites'])}]" if f["sites"] else ""), f["risk"], f["recommendation"]] for f in findings]


def settings_sentence(data: dict[str, Any]) -> str:
    s = data["summary"]
    sound = sorted({x for c in data["clients"] for x in c.get("sound", [])})
    text = (f"{s['clients']} client(s) lu(s). Constats : {s['élevée']} de gravité élevée, {s['moyenne']} moyenne, {s['info']} d'information. ")
    if sound:
        text += "Points solides : " + " ; ".join(sound) + ". "
    return text + data["note"]
