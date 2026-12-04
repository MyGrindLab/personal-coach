import type { MouseEvent, ReactNode } from 'react';
import { openExternalLink } from '../telegram';

/** Opens outside the Telegram webview (Telegram.WebApp.openLink), falls back to a new tab. */
export function ExternalLink({ href, children }: { href: string; children: ReactNode }) {
  const onClick = (event: MouseEvent<HTMLAnchorElement>) => {
    event.preventDefault();
    openExternalLink(href);
  };
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" onClick={onClick}>
      {children}
    </a>
  );
}
