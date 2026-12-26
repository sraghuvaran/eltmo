/** Only web (and in-app) addresses become links: a BI tool or a pull request must not be able to hand us a javascript: URL. */
const SAFE_URL = /^(https?:\/\/|\/(?!\/)|mailto:)/i

export function safeUrl(url: string | null | undefined): string | undefined {
  const u = (url ?? '').trim()
  return SAFE_URL.test(u) ? u : undefined
}
