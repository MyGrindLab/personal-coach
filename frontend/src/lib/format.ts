import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { parseIsoDate } from './dates';

/** Locale-aware formatters bound to the current UI language. */
export function useFormatters() {
  const { i18n } = useTranslation();
  const locale = i18n.language;
  return useMemo(() => {
    const day = new Intl.DateTimeFormat(locale, { day: 'numeric', month: 'short' });
    const weekday = new Intl.DateTimeFormat(locale, {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
    });
    const full = new Intl.DateTimeFormat(locale, {
      day: 'numeric',
      month: 'long',
      year: 'numeric',
    });
    const dateTime = new Intl.DateTimeFormat(locale, {
      day: 'numeric',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
    });
    const asDate = (iso: string) => parseIsoDate(iso) ?? new Date(iso);
    return {
      /** "3 Dec" */
      shortDate: (iso: string) => day.format(asDate(iso)),
      /** "Wed, 3 Dec" */
      weekdayDate: (iso: string) => weekday.format(asDate(iso)),
      /** "3 December 2026" */
      longDate: (iso: string) => full.format(asDate(iso)),
      /** "3 Dec, 07:15" for a timestamp */
      dateTime: (iso: string) => dateTime.format(new Date(iso)),
      number: (value: number, digits = 0) =>
        new Intl.NumberFormat(locale, { maximumFractionDigits: digits }).format(value),
    };
  }, [locale]);
}
