export interface Health {
  status: 'ok';
  version: '0.1.0';
  capabilities: {
    catalog: boolean;
    image_import: boolean;
    ocr: boolean;
    mumu_capture: boolean;
    collector_receive?: boolean;
    annotation_import?: boolean;
    bp_candidate_retrieval?: boolean;
    recognition_review?: boolean;
  };
  counts: { characters: number; evidence: number; imports: number };
}

export interface Character {
  id: string;
  name: string;
  source_name: string;
  source_id: string;
  verification_status: string;
}

export type SourceKind = 'manual' | 'phone' | 'mumu';

export interface EvidenceItem {
  id: string;
  filename: string;
  sha256: string;
  width: number;
  height: number;
  byte_size: number;
  media_type: string;
  image_url: string;
  duplicate: boolean;
  review_status: 'needs_review';
}

export interface Batch {
  id: string;
  source_kind: string;
  status: 'needs_review';
  created_at: string;
  items: EvidenceItem[];
}

export interface CatalogImportResult {
  created: number;
  existing: number;
  total: number;
  source: string;
}

export class ApiError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message);
    this.name = 'ApiError';
  }
}

function detailText(value: unknown): string | undefined {
  if (typeof value === 'string') return value;
  if (Array.isArray(value)) {
    const parts = value.map((entry: unknown) => {
      if (typeof entry === 'string') return entry;
      if (entry && typeof entry === 'object' && 'msg' in entry) {
        const message = String(entry.msg);
        const location = 'loc' in entry && Array.isArray(entry.loc)
          ? entry.loc.map(String).join(' / ')
          : '';
        return location ? `${location}：${message}` : message;
      }
      return '';
    }).filter(Boolean);
    return parts.length ? parts.join('；') : undefined;
  }
  return undefined;
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      credentials: 'same-origin',
      cache: 'no-store',
    });
  } catch (error) {
    if (isAbort(error)) throw error;
    throw new Error('无法连接本地服务，请确认后端已启动后重试。');
  }
  if (!response.ok) {
    let detail: string | undefined;
    try {
      const body: unknown = await response.json();
      if (body && typeof body === 'object' && 'detail' in body) {
        detail = detailText(body.detail);
      }
    } catch {
      // An HTML proxy error is not useful to display to the user.
    }
    const fallback = response.status === 413
      ? '上传超过服务限制，请减少图片数量或大小。'
      : response.status === 403
        ? '本地会话校验失败，请刷新页面后重试。'
        : response.status === 409
          ? '当前操作存在冲突，请检查来源文件后重试。'
          : `请求失败（HTTP ${response.status}），请稍后重试。`;
    throw new ApiError(detail || fallback, response.status);
  }
  try {
    return await response.json() as T;
  } catch {
    throw new Error('本地服务返回了无法读取的数据，请刷新后重试。');
  }
}

// Session credentials live only in this module's memory, never browser storage.
let sessionToken: string | undefined;
let sessionRequest: Promise<string> | undefined;

async function getSessionToken(): Promise<string> {
  if (sessionToken) return sessionToken;
  if (!sessionRequest) {
    sessionRequest = request<{ token: string }>('/api/session')
      .then(({ token }) => {
        if (typeof token !== 'string' || !token) {
          throw new Error('未取得有效的本地会话，请刷新页面后重试。');
        }
        sessionToken = token;
        return token;
      })
      .finally(() => { sessionRequest = undefined; });
  }
  return sessionRequest;
}

export async function write<T>(path: string, body?: BodyInit, extraHeaders: Record<string, string> = {}): Promise<T> {
  const token = await getSessionToken();
  try {
    return await request<T>(path, {
      method: 'POST',
      headers: { ...extraHeaders, 'X-Session-Token': token },
      body,
    });
  } catch (error) {
    if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
      sessionToken = undefined;
    }
    // Never retry a write automatically: its result may already be committed.
    throw error;
  }
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : '操作未完成，请重试。';
}

export const api = {
  health: (signal?: AbortSignal) => request<Health>('/api/health', { signal }),
  characters: (query: string, signal?: AbortSignal) => {
    const params = new URLSearchParams({ q: query, limit: '40' });
    return request<{ items: Character[]; total: number }>(`/api/characters?${params}`, { signal });
  },
  importCatalog: () => write<CatalogImportResult>('/api/catalog/import-default'),
  imports: (signal?: AbortSignal) => request<{ items: Batch[] }>('/api/imports', { signal }),
  batch: (id: string, signal?: AbortSignal) => request<Batch>(`/api/imports/${encodeURIComponent(id)}`, { signal }),
  upload: (files: File[], source: SourceKind) => {
    const data = new FormData();
    files.forEach(file => data.append('files', file));
    data.append('source_kind', source);
    return write<Batch>('/api/imports', data);
  },
};

export function originalImageUrl(path: string): string | null {
  try {
    const url = new URL(path, window.location.origin);
    if (url.origin !== window.location.origin || !['http:', 'https:'].includes(url.protocol)) return null;
    return url.href;
  } catch {
    return null;
  }
}
