/**
 * Multipart uploads over `XMLHttpRequest`, because `fetch` reports no upload progress. The only
 * requests made outside the generated client; paths, fields and answers are typed from it.
 */
import { errorFromResponse, networkError } from "@/lib/api/errors";
import type { paths } from "@/lib/api/schema";

type Post<P extends keyof paths> = NonNullable<paths[P]["post"]>;

type Multipart<P extends keyof paths> =
  Post<P> extends {
    requestBody: { content: { "multipart/form-data": infer Body } };
  }
    ? Body
    : never;

export type UploadPath = {
  [P in keyof paths]: [Multipart<P>] extends [never] ? never : P;
}[keyof paths];

type Json<R> = R extends { content: { "application/json": infer Body } }
  ? Body
  : never;

export type UploadResult<P extends UploadPath> = Json<
  Post<P>["responses"][keyof Post<P>["responses"] & (200 | 201 | 202)]
>;

type ParamsOf<P extends UploadPath> = Post<P> extends {
  parameters: infer Value;
}
  ? Value
  : never;

export interface UploadOptions<P extends UploadPath> {
  /** `path` and `query` parameters, as the generated client takes them. */
  params?: {
    path?: ParamsOf<P> extends { path?: infer Value } ? Value : never;
    query?: ParamsOf<P> extends { query?: infer Value } ? Value : never;
  };
  /** Form fields sent besides the files, such as a dataset's `name`. */
  fields?: Record<string, string | null | undefined>;
  /** Percent of the request body sent, 0 to 100. */
  onProgress?: (percent: number) => void;
  signal?: AbortSignal;
}

function buildUrl(
  path: string,
  params: { path?: unknown; query?: unknown } | undefined,
): string {
  const values = (params?.path ?? {}) as Record<string, unknown>;
  const filled = path.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = values[name];
    if (value === undefined || value === null || value === "") {
      throw new Error(`Missing path parameter ${name}`);
    }
    return encodeURIComponent(String(value));
  });
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params?.query ?? {})) {
    if (value !== undefined && value !== null) query.set(name, String(value));
  }
  const search = query.toString();
  return search ? `${filled}?${search}` : filled;
}

/** Throws the same `ApiError` as the client, and an `AbortError` when `signal` aborts. */
export function uploadFiles<P extends UploadPath>(
  path: P,
  field: keyof Multipart<P> & string,
  files: readonly File[],
  options: UploadOptions<P> = {},
): Promise<UploadResult<P>> {
  const { onProgress, signal } = options;
  const aborted = () =>
    new DOMException("The upload was cancelled.", "AbortError");
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(aborted());
      return;
    }
    const form = new FormData();
    for (const [name, value] of Object.entries(options.fields ?? {})) {
      if (value !== undefined && value !== null) form.append(name, value);
    }
    for (const file of files) form.append(field, file);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", buildUrl(path, options.params));
    xhr.setRequestHeader("accept", "application/json");
    const cancel = () => xhr.abort();
    const settle = () => signal?.removeEventListener("abort", cancel);
    signal?.addEventListener("abort", cancel);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress?.(Math.round((event.loaded / event.total) * 100));
      }
    };
    xhr.onload = () => {
      settle();
      const failure = () =>
        errorFromResponse(
          xhr.status,
          xhr.responseText,
          (name) => xhr.getResponseHeader(name),
          "POST",
        );
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(failure());
        return;
      }
      try {
        resolve(JSON.parse(xhr.responseText) as UploadResult<P>);
      } catch {
        reject(failure());
      }
    };
    xhr.onerror = () => {
      settle();
      reject(networkError("POST"));
    };
    xhr.onabort = () => {
      settle();
      reject(aborted());
    };
    xhr.send(form);
  });
}
