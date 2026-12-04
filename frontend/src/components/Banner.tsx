import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';

export type BannerTone = 'info' | 'warning' | 'danger';

/** A link to an in-app route, or a button for an action that isn't navigation. */
export type BannerAction = { to: string; label: string } | { onClick: () => void; label: string };

export function Banner({
  tone,
  title,
  children,
  action,
}: {
  tone: BannerTone;
  title?: string;
  children: ReactNode;
  action?: BannerAction;
}) {
  return (
    <div className={`banner banner--${tone}`} role={tone === 'danger' ? 'alert' : 'status'}>
      <div className="banner__text">
        {title && <strong className="banner__title">{title}</strong>}
        <span>{children}</span>
      </div>
      {action &&
        ('to' in action ? (
          <Link className="banner__action" to={action.to}>
            {action.label}
          </Link>
        ) : (
          <button type="button" className="banner__action link-button" onClick={action.onClick}>
            {action.label}
          </button>
        ))}
    </div>
  );
}
