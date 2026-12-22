// On AWS, POST /api/analyst/trigger-retrain only queues the retrain (SQS) and
// returns { status: "queued", job_id }. This polls the job until the retrain
// worker finishes it, so the UI can refresh once the new model is live.

export type RetrainJobStatus = "succeeded" | "rejected" | "failed" | "timeout";

const TERMINAL = new Set(["succeeded", "rejected"]);

export async function waitForRetrainJob(
  apiBaseUrl: string,
  jobId: string,
  { intervalMs = 5000, timeoutMs = 20 * 60 * 1000 } = {},
): Promise<RetrainJobStatus> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
    try {
      const res = await fetch(`${apiBaseUrl}/api/analyst/retrain-jobs/${encodeURIComponent(jobId)}`);
      if (!res.ok) continue;
      const job = await res.json();
      if (TERMINAL.has(job.status)) return job.status;
      // "failed" isn't final: SQS retries the job until it lands in the
      // dead-letter queue, so keep polling until the deadline.
    } catch {
      // transient network error: keep polling
    }
  }
  return "timeout";
}
