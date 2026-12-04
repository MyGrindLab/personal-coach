import { buildAllowedHosts, hostnameOf } from './devHosts';

describe('hostnameOf', () => {
  it('extracts the hostname of an http(s) URL', () => {
    expect(hostnameOf('https://coach.example.com/app?x=1')).toBe('coach.example.com');
    expect(hostnameOf('  https://Coach.Example.com:8443  ')).toBe('coach.example.com');
    expect(hostnameOf('http://localhost:5174')).toBe('localhost');
  });

  it.each([
    undefined,
    '',
    '   ',
    '<https://... tunnel url>',
    'https://<your-domain>',
    'not a url',
    'coach.example.com',
    'ftp://coach.example.com',
  ])('ignores %j', (value) => {
    expect(hostnameOf(value)).toBeNull();
  });
});

describe('buildAllowedHosts', () => {
  it('keeps the trycloudflare default when nothing is set', () => {
    expect(buildAllowedHosts([undefined, undefined])).toEqual(['.trycloudflare.com']);
  });

  it('adds a custom domain', () => {
    expect(buildAllowedHosts(['https://coach.example.com', undefined])).toEqual([
      '.trycloudflare.com',
      'coach.example.com',
    ]);
  });

  it('adds both hostnames when the Mini App and webhook use different domains', () => {
    const urls = ['https://app.example.com', 'https://hooks.example.org/tg'];
    expect(buildAllowedHosts(urls)).toEqual([
      '.trycloudflare.com',
      'app.example.com',
      'hooks.example.org',
    ]);
  });

  it('ignores placeholders and invalid values', () => {
    expect(buildAllowedHosts(['<https://... tunnel url>', 'nope', ''])).toEqual([
      '.trycloudflare.com',
    ]);
  });

  it('has no duplicates', () => {
    const hosts = buildAllowedHosts([
      'https://coach.example.com',
      'https://COACH.example.com/tg/webhook',
    ]);
    expect(hosts).toEqual(['.trycloudflare.com', 'coach.example.com']);
    expect(new Set(hosts).size).toBe(hosts.length);
  });
});
