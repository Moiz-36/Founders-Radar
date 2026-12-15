import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";
import { createIpLimiter, startDemoSession } from "@/lib/demo";
import { pipelineHeaders } from "@/lib/pipelineFetch";

// "Try the demo" (find.md section 8). Signs the visitor into the shared, read-only demo
// account: the pipeline asks Supabase's admin API for a one-time sign-in token (POST
// /demo/session, no email sent), and verifyOtp turns it into the usual session cookie, so every
// login check and database rule applies unchanged. Posted to by a plain <form>, so it answers
// with redirects.
const limiter = createIpLimiter(10, 60_000);

// Room for a cold-starting backend (the token request itself gives up after 20s).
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

  const result = await startDemoSession({
    ip,
    limiter,
    fetchToken: async (signal) => {
      const base = process.env.PIPELINE_API_BASE_URL;
      if (!base) return null;
      const res = await fetch(`${base}/demo/session`, { method: "POST", headers: pipelineHeaders(), body: "", signal });
      if (!res.ok) return null;
      return ((await res.json()) as { token_hash?: string }).token_hash ?? null;
    },
    verify: (tokenHash) => supabase.auth.verifyOtp({ token_hash: tokenHash, type: "email" }),
  });

  const target = result.ok ? "/dashboard" : `/login?demo=${result.status === 429 ? "busy" : "unavailable"}`;
  return NextResponse.redirect(new URL(target, request.url), 303);
}
