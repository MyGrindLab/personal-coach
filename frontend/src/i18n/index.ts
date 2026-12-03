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

export { i18n };
