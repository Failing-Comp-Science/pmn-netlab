export interface ParallelStartupResult<TLab, TSession> {
  lab: TLab | null;
  labError: unknown | null;
  session: TSession | null;
  sessionError: unknown | null;
}

/**
 * Execute public lab metadata fetch and session initialization concurrently
 * with completely independent error handling.
 */
export async function runParallelStartup<TLab, TSession>(
  fetchLab: () => Promise<TLab>,
  ensureSession: () => Promise<TSession>,
  callbacks?: {
    onLab?: (lab: TLab) => void;
    onLabError?: (err: unknown) => void;
    onSession?: (session: TSession) => void;
    onSessionError?: (err: unknown) => void;
  }
): Promise<ParallelStartupResult<TLab, TSession>> {
  let lab: TLab | null = null;
  let labError: unknown | null = null;
  let session: TSession | null = null;
  let sessionError: unknown | null = null;

  await Promise.all([
    fetchLab()
      .then((res) => {
        lab = res;
        callbacks?.onLab?.(res);
      })
      .catch((err) => {
        labError = err;
        callbacks?.onLabError?.(err);
      }),
    ensureSession()
      .then((res) => {
        session = res;
        callbacks?.onSession?.(res);
      })
      .catch((err) => {
        sessionError = err;
        callbacks?.onSessionError?.(err);
      }),
  ]);

  return { lab, labError, session, sessionError };
}
