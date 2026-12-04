import type { ReactNode } from 'react';
import { useId } from 'react';

/** A titled section. The heading labels the region for screen readers. */
export function Card({
  title,
  children,
  actions,
}: {
  title: string;
  children: ReactNode;
  actions?: ReactNode;
}) {
  const id = useId();
  return (
    <section className="card" aria-labelledby={id}>
      <header className="card__header">
        <h2 id={id} className="card__title">
          {title}
        </h2>
        {actions}
      </header>
      {children}
    </section>
  );
}
