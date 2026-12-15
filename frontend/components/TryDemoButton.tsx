// "Try the demo" (find.md section 8): a plain form post, so it works before any JS loads. The
// route signs the visitor into the shared, read-only demo account and redirects to the dashboard.
export function TryDemoButton({ className }: { className?: string }) {
  return (
    <form action="/api/demo/login" method="post">
      <button
        type="submit"
        className={
          className ??
          "flex h-10 items-center rounded-lg border border-border px-5 text-sm font-medium text-ink transition hover:bg-hover dark:border-border-dark dark:text-ink-dark dark:hover:bg-hover-dark"
        }
      >
        Try the demo
      </button>
    </form>
  );
}
