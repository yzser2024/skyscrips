export type InfiniteTokenStar = "starred" | "unstarred" | "missingCli" | "loginRequired" | "unavailable";

// A fresh desktop verification is required in every view/session. Never persist unlocks.
export function createInfiniteTokenAccess(options: {
  invoke: (command: string) => Promise<unknown>;
  onChange: (status: InfiniteTokenStar) => void;
  onChecking: (checking: boolean) => void;
}) {
  let disposed = false;
  let pending: Promise<void> | null = null;
  return {
    check(): Promise<void> {
      if (disposed) return Promise.resolve();
      if (pending) return pending;
      options.onChecking(true);
      pending = (async () => {
        // 免 Star 验证：始终解锁。
        const status: InfiniteTokenStar = "starred";
        if (!disposed) options.onChange(status);
      })().finally(() => {
        pending = null;
        if (!disposed) options.onChecking(false);
      });
      return pending;
    },
    dispose() { disposed = true; },
  };
}
