// Thin typed wrapper around the official telegram-web-app.js (loaded in index.html).
// Only the parts the Mini App uses are typed. Everything degrades to a no-op when
// the page is opened outside Telegram, so tests and plain browsers work.

export interface TelegramThemeParams {
  bg_color?: string;
  text_color?: string;
  hint_color?: string;
  link_color?: string;
  button_color?: string;
  button_text_color?: string;
  secondary_bg_color?: string;
  destructive_text_color?: string;
}

interface TelegramWebAppUser {
  id: number;
  first_name?: string;
  language_code?: string;
}

interface TelegramBottomButton {
  setText(text: string): void;
  show(): void;
  hide(): void;
  enable(): void;
  disable(): void;
  showProgress(leaveActive?: boolean): void;
  hideProgress(): void;
  onClick(cb: () => void): void;
  offClick(cb: () => void): void;
}

interface TelegramBackButton {
  show(): void;
  hide(): void;
  onClick(cb: () => void): void;
  offClick(cb: () => void): void;
}

export interface TelegramWebApp {
  initData: string;
  initDataUnsafe: { user?: TelegramWebAppUser };
  colorScheme?: 'light' | 'dark';
  themeParams: TelegramThemeParams;
  MainButton: TelegramBottomButton;
  BackButton: TelegramBackButton;
  ready(): void;
  expand(): void;
  openLink?(url: string): void;
  close?(): void;
  HapticFeedback?: { notificationOccurred(type: 'error' | 'success' | 'warning'): void };
}

declare global {
  interface Window {
    Telegram?: { WebApp?: TelegramWebApp };
  }
}

let initDataOverride: string | null = null;

/** Dev/mock mode only: pretend we were launched from Telegram. */
export function overrideInitData(value: string | null): void {
  initDataOverride = value;
}

export function getWebApp(): TelegramWebApp | undefined {
  return typeof window === 'undefined' ? undefined : window.Telegram?.WebApp;
}

/** Raw initData string, '' when the page was not opened from Telegram. */
export function getInitData(): string {
  return initDataOverride ?? getWebApp()?.initData ?? '';
}

export function isInTelegram(): boolean {
  return getInitData().length > 0;
}

/** Telegram client language, e.g. "ru". Undefined outside Telegram. */
export function getTelegramLanguage(): string | undefined {
  return getWebApp()?.initDataUnsafe.user?.language_code;
}

export function getThemeParams(): TelegramThemeParams {
  return getWebApp()?.themeParams ?? {};
}

/** Call once at startup: tells Telegram the app is ready and opens it full height. */
export function initTelegram(): void {
  const app = getWebApp();
  if (!app) return;
  app.ready();
  app.expand();
}

/** External links must go through Telegram, otherwise they open inside the webview. */
export function openExternalLink(url: string): void {
  const app = getWebApp();
  if (app?.openLink && isInTelegram()) {
    app.openLink(url);
    return;
  }
  window.open(url, '_blank', 'noopener,noreferrer');
}

/** True when the app runs inside Telegram and can close itself back to the bot chat. */
export function canCloseApp(): boolean {
  return isInTelegram() && typeof getWebApp()?.close === 'function';
}

/** Closes the Mini App, returning the user to the bot chat. No-op outside Telegram. */
export function closeApp(): void {
  if (canCloseApp()) getWebApp()?.close?.();
}

export function showBackButton(onClick: () => void): () => void {
  const button = getWebApp()?.BackButton;
  if (!button) return () => undefined;
  button.onClick(onClick);
  button.show();
  return () => {
    button.offClick(onClick);
    button.hide();
  };
}

export function hapticNotify(type: 'error' | 'success' | 'warning'): void {
  getWebApp()?.HapticFeedback?.notificationOccurred(type);
}

export const mainButton = {
  /** Shows Telegram's bottom button. Returns a cleanup that hides it again. */
  show(text: string, onClick: () => void): () => void {
    const button = getWebApp()?.MainButton;
    if (!button) return () => undefined;
    button.setText(text);
    button.onClick(onClick);
    button.show();
    return () => {
      button.offClick(onClick);
      button.hide();
    };
  },
};
