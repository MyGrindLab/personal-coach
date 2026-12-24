// Dev-server only (imported by vite.config.ts): which Host headers Vite accepts.
// Pure on purpose so it can be unit-tested without starting Vite.

/** Always allowed: quick tunnels from `make tunnel`. Leading dot = any subdomain. */
export const DEFAULT_ALLOWED_HOSTS: readonly string[] = ['.trycloudflare.com'];

/**
 * Hostname of an absolute http(s) URL, or null for unset, `<...>` placeholders
 * (as shipped in infrastructure/.env.example) and anything that doesn't parse.
 */
export function hostnameOf(value: string | undefined): string | null {
  const raw = value?.trim();
  if (!raw || raw.includes('<') || raw.includes('>')) return null;
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') return null;
  return url.hostname.toLowerCase() || null;
}

/** DEFAULT_ALLOWED_HOSTS plus the hostname of every valid URL given, without duplicates. */
export function buildAllowedHosts(urls: ReadonlyArray<string | undefined>): string[] {
  const hosts = new Set<string>(DEFAULT_ALLOWED_HOSTS);
  for (const value of urls) {
    const host = hostnameOf(value);
    if (host) hosts.add(host);
  }
  return [...hosts];
}
