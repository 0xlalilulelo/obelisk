/** Errors raised by the API client, and plain-language text for showing them. */

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

/** The chat stream closed before the coach finished (no `done` or `error` event). */
export class StreamInterruptedError extends Error {
  constructor() {
    super('The connection dropped before the coach finished replying.');
    this.name = 'StreamInterruptedError';
  }
}

/** Turn any thrown value into one sentence a non-technical person can act on. */
export function describeError(error: unknown): string {
  if (error instanceof StreamInterruptedError) {
    return `${error.message} Check the conversation — if the reply is missing, send it again.`;
  }
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) {
      return 'Your session has expired. Sign out and sign back in.';
    }
    if (error.status === 402) {
      return error.message || 'This needs an active subscription.';
    }
    if (error.status === 429) {
      // A usage limit comes with its own explanation (when it resets); a burst of
      // requests only says "Rate limit exceeded".
      const explained = error.message && !error.message.startsWith('Rate limit exceeded');
      return explained ? error.message : 'Too many requests just now. Wait a minute and try again.';
    }
    if (error.status >= 500) {
      return 'The server had a problem. Nothing was changed — try again in a moment.';
    }
    return error.message || `The request failed (${error.status}).`;
  }
  if (error instanceof TypeError) {
    // fetch() rejects with a TypeError when the network or server is unreachable.
    return "Can't reach the server. Check your internet connection and try again.";
  }
  if (error instanceof DOMException && error.name === 'AbortError') {
    return 'Cancelled.';
  }
  if (error instanceof Error && error.message) return error.message;
  return 'Something went wrong. Try again.';
}
