import type { AuditFields } from "./audit";
import { apiFetch } from "./http";
import { getApiBase } from "./baseUrl";
import { readApiErrorMessage } from "./errors";

export interface JournalEntryAttachmentOut extends AuditFields {
  id: number;
  summary: string;
  external_reference: string | null;
  mime_type: string;
  original_filename: string | null;
  created_at: string;
  updated_at: string;
}

export function attachmentMimeSupportsInlinePreview(mimeType: string): boolean {
  const base = mimeType.toLowerCase().split(";")[0]?.trim() ?? "";
  return (
    base === "image/jpeg" ||
    base === "image/jpg" ||
    base === "image/png" ||
    base === "application/pdf"
  );
}

export async function listJournalEntryAttachments(
  entryId: number,
): Promise<JournalEntryAttachmentOut[]> {
  const response = await apiFetch(`${getApiBase()}/journal-entries/${entryId}/attachments`);
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json();
}

export interface UploadJournalEntryAttachmentParams {
  file: File;
  summary: string;
  externalReference?: string | null;
  /** From ledger settings; checked before upload so oversized files fail in the UI (#263). */
  maxUploadBytes: number;
}

/** Match server wording in ``read_upload_part_limited`` / HTTP 413 responses. */
export function attachmentUploadLimitMessage(maxBytes: number): string {
  return `attachment exceeds maximum size of ${maxBytes} bytes`;
}

export function isAttachmentOverUploadLimit(fileSize: number, maxBytes: number): boolean {
  return fileSize > maxBytes;
}

export async function uploadJournalEntryAttachment(
  entryId: number,
  params: UploadJournalEntryAttachmentParams,
): Promise<JournalEntryAttachmentOut> {
  if (isAttachmentOverUploadLimit(params.file.size, params.maxUploadBytes)) {
    throw new Error(attachmentUploadLimitMessage(params.maxUploadBytes));
  }
  const body = new FormData();
  body.append("file", params.file);
  body.append("summary", params.summary);
  const ext = params.externalReference?.trim();
  if (ext) {
    body.append("external_reference", ext);
  }
  let response: Response;
  try {
    response = await apiFetch(`${getApiBase()}/journal-entries/${entryId}/attachments`, {
      method: "POST",
      body,
    });
  } catch (err) {
    if (isAttachmentOverUploadLimit(params.file.size, params.maxUploadBytes)) {
      throw new Error(attachmentUploadLimitMessage(params.maxUploadBytes));
    }
    const message = err instanceof Error ? err.message : "Upload failed";
    if (/networkerror|failed to fetch/i.test(message)) {
      throw new Error("Upload failed — check your connection and try again.");
    }
    throw err instanceof Error ? err : new Error(message);
  }
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json();
}

export async function scanJournalEntryAttachment(
  entryId: number,
  params: { summary: string; externalReference?: string | null },
): Promise<JournalEntryAttachmentOut> {
  const body: { summary: string; external_reference?: string } = { summary: params.summary };
  const ext = params.externalReference?.trim();
  if (ext) {
    body.external_reference = ext;
  }
  const response = await apiFetch(`${getApiBase()}/journal-entries/${entryId}/attachments/scan`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  return response.json();
}

export async function fetchJournalEntryAttachmentBlob(
  entryId: number,
  attachmentId: number,
): Promise<{ blob: Blob; contentType: string | null }> {
  const response = await apiFetch(
    `${getApiBase()}/journal-entries/${entryId}/attachments/${attachmentId}`,
  );
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
  const blob = await response.blob();
  return { blob, contentType: response.headers.get("Content-Type") };
}

export async function unlinkJournalEntryAttachment(entryId: number, attachmentId: number): Promise<void> {
  const response = await apiFetch(
    `${getApiBase()}/journal-entries/${entryId}/attachments/${attachmentId}`,
    { method: "DELETE" },
  );
  if (!response.ok) {
    throw new Error(await readApiErrorMessage(response));
  }
}
