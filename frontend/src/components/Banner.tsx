import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';

export type BannerTone = 'info' | 'warning' | 'danger';

export function Banner({
  tone,
  title,
  children,
  action,
}: {
  tone: BannerTone;
  title?: string;
  children: ReactNode;
  action?: { to: string; label: string };
}) {
  return (
    <div className={`banner banner--${tone}`} role={tone === 'danger' ? 'alert' : 'status'}>
      <div className="banner__text">
        {title && <strong className="banner__title">{title}</strong>}
        <span>{children}</span>
      </div>
      {action && (
        <Link className="banner__action" to={action.to}>
          {action.label}
        </Link>
      )}
    </div>
  );
}
