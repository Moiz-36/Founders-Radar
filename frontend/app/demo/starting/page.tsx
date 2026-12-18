import { Loader2 } from "lucide-react";
import { AuthShell } from "@/components/AuthShell";
import { DemoRetryForm } from "@/components/DemoRetryForm";
import { parseDemoAttempt } from "@/lib/demo";

// Shown while the backend starts up after a quiet spell (Cloud Run scales to zero). The form
// posts to the demo sign-in again on its own; /api/demo/login sends the visitor on to the
// dashboard, back here for another try, or to an error once the backend has had long enough.
export default async function DemoStartingPage({
  searchParams,
}: {
  searchParams: Promise<{ attempt?: string }>;
}) {
  const attempt = parseDemoAttempt((await searchParams).attempt);
  return (
    <AuthShell>
      <div className="w-full max-w-[380px] rounded-lg border border-border bg-canvas p-6 text-center shadow-[0_1px_2px_0_rgba(60,64,67,0.08)] dark:border-border-dark dark:bg-surface-dark">
        <Loader2 size={28} className="mx-auto animate-spin text-brand" aria-hidden="true" />
        <h1 className="mt-4 font-heading text-xl font-semibold text-ink dark:text-ink-dark">
          Starting the demo
        </h1>
        <p className="mt-2 text-sm text-ink-muted dark:text-ink-muted-dark" role="status">
          The server is waking up. This can take up to a minute the first time. You&apos;ll be
          taken to the demo as soon as it&apos;s ready.
        </p>
        <DemoRetryForm attempt={attempt} />
      </div>
    </AuthShell>
  );
}
