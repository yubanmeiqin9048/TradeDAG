export interface TaskProgress {
  operation_id: string;
  request_id: string;
  action: string;
  configuration_version: number;
  status: "queued" | "running" | "completed" | "blocked" | "failed" | "interrupted";
  error_code: string | null;
  message: string;
  created_at: string;
  updated_at: string;
}
export interface Overview {
  automation: { buy: boolean; sell: boolean };
  configuration_version: number;
  recent_tasks: TaskProgress[];
}
export interface SystemStatus {
  configuration: { valid: boolean; message: string };
  deployment: {
    host: string; port: number; data_dir: string; workers: number;
    schema_revision: string; source_credentials_configured: boolean;
  };
  terminal: { state: string; message: string };
  market_data?: {
    calendar: DataSourceStatus; history: DataSourceStatus;
    acceptance: { state: string; available: boolean; message: string };
    calendar_contract: string;
    units: { price: string; volume: string; amount: string };
  };
  capabilities: Record<string, { available: boolean; message: string }>;
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new Error("无法连接本机核心，请确认程序仍在运行后重试。");
  }
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "请求未完成，请刷新后重试。");
  }
  return response.json();
}

export interface DataSourceStatus {
  state: string; source: string; cached_rows: number;
  coverage_start: string | null; coverage_end: string | null;
  fetched_at: string | null; last_success: string | null;
  error_code: string | null; message: string;
}
