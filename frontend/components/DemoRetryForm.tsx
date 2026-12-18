"use client";

import { useEffect, useRef } from "react";

// Posts the demo sign-in again after a short pause. Without JavaScript the button does it.
export function DemoRetryForm({ attempt }: { attempt: number }) {
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    const timer = setTimeout(() => form.current?.requestSubmit(), 1500);
    return () => clearTimeout(timer);
  }, []);
  return (
    <form ref={form} action="/api/demo/login" method="post" className="mt-5">
      <input type="hidden" name="attempt" value={attempt} />
      <noscript>
        <button
          type="submit"
          className="h-9 w-full rounded-lg border border-border text-sm font-medium text-ink dark:border-border-dark dark:text-ink-dark"
        >
          Try again
        </button>
      </noscript>
    </form>
  );
}
