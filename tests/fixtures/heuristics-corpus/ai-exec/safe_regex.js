const AUTOLINK = /\bhttps?:\/\/[^\s]+/g;

export function extractUrls(line) {
  const regexHit = AUTOLINK.exec(line);
  const inlineHit = /^[a-z]+$/.exec(line);
  return { regexHit, inlineHit };
}
