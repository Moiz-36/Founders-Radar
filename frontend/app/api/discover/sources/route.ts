import { NextRequest, NextResponse } from "next/server";
import { pipelineErrorResponse, pipelineHeaders } from "@/lib/pipelineFetch";
import { limitAction } from "@/lib/actionLimit";
import { rejectIfDemo } from "@/lib/demo";
import { createClient } from "@/lib/supabase/server";

// See app/api/discover/competitors/route.ts for why this only checks auth, not ownership.
export async function POST(request: NextRequest) {
  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    return NextResponse.json({ error: "Not authenticated" }, { status: 401 });
  }

  const pipelineBaseUrl = process.env.PIPELINE_API_BASE_URL;
  if (!pipelineBaseUrl) {
    return NextResponse.json({ error: "PIPELINE_API_BASE_URL is not configured" }, { status: 503 });
  }

  const demoRefusal = await rejectIfDemo(supabase);
  if (demoRefusal) return demoRefusal;
  const limited = await limitAction(supabase, "discover_sources");
  if (limited) return limited;

  const body = await request.json();

  try {
    const response = await fetch(`${pipelineBaseUrl}/discover/sources`, {
      method: "POST",
      headers: pipelineHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      return pipelineErrorResponse(response, "Discovery failed");
    }
    return NextResponse.json(await response.json());
  } catch {
    return NextResponse.json({ error: "Could not reach the pipeline service" }, { status: 502 });
  }
}
