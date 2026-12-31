import { jobKeys } from "@librephotos/api-client";
import { useMutation, useQuery } from "@tanstack/react-query";
import { apiClient, queryClient } from "../api";
import { startJob } from "../jobs/startJob";

export type TakeoutLayout = "shard" | "relative";

export type TakeoutArchiveItem = {
  name: string;
  size_bytes: number;
  completed: boolean;
  errors: number;
};

export type TakeoutLastJob = {
  job_id: string;
  finished_at: string | null;
  failed: boolean;
  zips_processed: number;
  zips_skipped: number;
  zips_deleted: number;
  media_added: number;
  media_deduplicated: number;
  sidecars_associated: number;
  sidecars_pending: number;
  sidecar_conflicts: number;
  errors: number;
};

export type TakeoutStatus = {
  source_subdir: string;
  dest_subdir: string;
  source_exists: boolean;
  archive_count: number;
  total_size_bytes: number;
  completed_count: number;
  remaining_count: number;
  payload_count: number;
  source_paths_count: number;
  pending_sidecars: number;
  allow_upload: boolean;
  available_subdirs: string[];
  last_job: TakeoutLastJob | null;
  archives: TakeoutArchiveItem[];
};

export type TakeoutImportRequest = {
  source_subdir: string;
  dest_subdir: string;
  layout: TakeoutLayout;
  keep_json: boolean;
  delete_processed_zips: boolean;
  force_replay: boolean;
  scan_after_import: boolean;
};

export type TakeoutJobStarted = {
  status: boolean;
  job_id: string;
  job_ids?: string[];
};

export type TakeoutUploadChunkResponse = {
  upload_id: string;
  filename: string;
  chunk_index: number;
  total_chunks: number;
  completed: boolean;
  source_subdir: string;
  size_bytes: number;
};

export const TAKEOUT_UPLOAD_SUBDIR = ".takeout_uploads";
const CHUNK_SIZE_BYTES = 5 * 1024 * 1024;

export const takeoutKeys = {
  all: ["takeout"] as const,
  status: (sourceSubdir: string, destSubdir: string) =>
    ["takeout", "status", sourceSubdir, destSubdir] as const,
};

export function useTakeoutStatusQuery(
  sourceSubdir: string,
  destSubdir: string,
  enabled: boolean
) {
  return useQuery({
    queryKey: takeoutKeys.status(sourceSubdir, destSubdir),
    queryFn: () => {
      const params = new URLSearchParams({
        source_subdir: sourceSubdir,
        dest_subdir: destSubdir,
      });
      return apiClient.get<TakeoutStatus>(`/takeout/status/?${params.toString()}`);
    },
    enabled: enabled && destSubdir.trim().length > 0,
    staleTime: 10_000,
  });
}

export function useStartTakeoutImportMutation() {
  return useMutation({
    mutationFn: (payload: TakeoutImportRequest) =>
      startJob(() => apiClient.post<TakeoutJobStarted>("/takeout/import/", payload)),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: jobKeys.worker() });
      void queryClient.invalidateQueries({ queryKey: jobKeys.all });
      void queryClient.invalidateQueries({ queryKey: takeoutKeys.all });
    },
  });
}

function makeUploadId(): string {
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
}

export async function uploadTakeoutZipChunked(
  file: File,
  onProgress?: (percent: number) => void
): Promise<TakeoutUploadChunkResponse> {
  const headerBytes = new Uint8Array(await file.slice(0, 4).arrayBuffer());
  const isZipHeader =
    headerBytes.length === 4 &&
    headerBytes[0] === 0x50 &&
    headerBytes[1] === 0x4b &&
    (headerBytes[2] === 0x03 || headerBytes[2] === 0x05 || headerBytes[2] === 0x07);
  if (!isZipHeader) {
    throw new Error(`${file.name} is not a valid ZIP archive.`);
  }
  const uploadId = makeUploadId();
  const totalChunks = Math.max(1, Math.ceil(file.size / CHUNK_SIZE_BYTES));
  let lastResponse: TakeoutUploadChunkResponse | null = null;

  for (let chunkIndex = 0; chunkIndex < totalChunks; chunkIndex += 1) {
    const start = chunkIndex * CHUNK_SIZE_BYTES;
    const end = Math.min(file.size, start + CHUNK_SIZE_BYTES);
    const slice = file.slice(start, end);
    const form = new FormData();
    form.append("upload_id", uploadId);
    form.append("filename", file.name);
    form.append("chunk_index", String(chunkIndex));
    form.append("total_chunks", String(totalChunks));
    form.append("chunk", slice, file.name);

    lastResponse = await apiClient.request<TakeoutUploadChunkResponse>(
      "/takeout/upload/",
      {
        method: "POST",
        body: form,
      }
    );
    if (onProgress) {
      onProgress(Math.round(((chunkIndex + 1) / totalChunks) * 100));
    }
  }

  if (lastResponse === null) {
    throw new Error("Upload produced no response");
  }
  return lastResponse;
}
