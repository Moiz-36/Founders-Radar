import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";
import { classifyTokenResponse, createIpLimiter, nextDemoStep, parseDemoAttempt, startDemoSession } from "@/lib/demo";
import { pipelineHeaders } from "@/lib/pipelineFetch";

// "Try the demo". Signs the visitor into the shared, read-only demo
// account: the pipeline asks Supabase's admin API for a one-time sign-in token (POST
// /demo/session, no email sent), and verifyOtp turns it into the usual session cookie, so every
// login check and database rule applies unchanged. Posted to by a plain <form>, so it answers
// with redirects. While the backend is still starting up, it redirects to /demo/starting, which
// waits and posts here again with the next attempt number.
const limiter = createIpLimiter(10, 60_000);

// Room for one 15s wait on the backend plus the sign-in itself.
export const maxDuration = 30;

export async function POST(request: NextRequest) {
  const ip = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim() || "unknown";
  const cookieStore = await cookies();
  const supabase = createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      cookies: {
        getAll() {
          return cookieStore.getAll();
        },
        setAll(cookiesToSet) {
          cookiesToSet.forEach(({ name, value, options }) => cookieStore.set(name, value, options));
        },
      },
    }
  );

  const form = await request.formData().catch(() => null);
  const attempt = parseDemoAttempt(form?.get("attempt")?.toString());
  const result = await startDemoSession({
    ip,
    limiter,
    fetchToken: async (signal) => {
      const base = process.env.PIPELINE_API_BASE_URL;
      if (!base) return { kind: "failed" };
      const res = await fetch(`${base}/demo/session`, { method: "POST", headers: pipelineHeaders(), body: "", signal });
      return classifyTokenResponse(res);
    },
    verify: (tokenHash) => supabase.auth.verifyOtp({ token_hash: tokenHash, type: "email" }),
  });

  return NextResponse.redirect(new URL(nextDemoStep(result, attempt), request.url), 303);
}
