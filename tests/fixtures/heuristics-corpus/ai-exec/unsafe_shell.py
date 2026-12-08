import subprocess


def run_shell(cmd: str) -> None:
    subprocess.run(cmd, shell=True, check=False)
