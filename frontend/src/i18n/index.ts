import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import en from './en.json';
import ru from './ru.json';
import type { Language } from '../api/types';

export const LANGUAGES: readonly Language[] = ['en', 'ru'];

/** Telegram's language_code (e.g. "ru", "en-US") mapped to a supported language. */
export function pickLanguage(code: string | undefined): Language {
  return code?.toLowerCase().startsWith('ru') ? 'ru' : 'en';
}

export function initI18n(initial: Language): typeof i18n {
  if (!i18n.isInitialized) {
    void i18n.use(initReactI18next).init({
      resources: { en: { translation: en }, ru: { translation: ru } },
      lng: initial,
      fallbackLng: 'en',
      interpolation: { escapeValue: false }, // React escapes already
    });
  } else if (i18n.language !== initial) {
    void i18n.changeLanguage(initial);
  }
  return i18n;
}

/**
 * Switches the UI to `lng` (the language saved on the server). Call it before the screens that
 * use it mount: a change made from a mount effect can be lost under StrictMode, where
 * react-i18next's re-run effects reset `t` to the same function and React skips the re-render.
 */
export async function applyLanguage(lng: Language): Promise<void> {
  if (i18n.isInitialized && i18n.language !== lng) await i18n.changeLanguage(lng);
}

export { i18n };
