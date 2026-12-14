
interface AppEnv {
  VITE_API_BASE?: string;
  PROD?: boolean;
}

const env = import.meta.env as AppEnv | undefined;

const fromEnv: string | undefined = env?.VITE_API_BASE;

export const API_BASE: string = fromEnv ?? (env?.PROD ? "" : "http://127.0.0.1:8000");
