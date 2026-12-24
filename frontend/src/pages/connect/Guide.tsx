import type { ReactNode } from 'react';

/** Numbered step-by-step instructions, collapsed once the service is connected. */
export function Guide({
  title,
  open,
  steps,
}: {
  title: string;
  open: boolean;
  steps: ReactNode[];
}) {
  return (
    <details className="guide" open={open}>
      <summary>{title}</summary>
      <ol className="guide__steps">
        {steps.map((step, index) => (
          <li key={index}>{step}</li>
        ))}
      </ol>
    </details>
  );
}
