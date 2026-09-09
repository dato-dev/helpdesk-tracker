/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Базовый URL API. Пусто — тот же origin, что и у страницы. */
  readonly VITE_API_BASE_URL: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
