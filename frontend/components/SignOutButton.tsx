"use client";

import { useRouter } from "next/navigation";
import { resetDraft } from "@/lib/newCompanyDraft";
import { createClient } from "@/lib/supabase/client";
import { forgetDemoStatus, useIsDemo } from "@/lib/useIsDemo";

export function SignOutButton({ className = "btn-text" }: { className?: string }) {
  const router = useRouter();
  const isDemo = useIsDemo();

  async function handleSignOut() {
    const supabase = createClient();
    // Visitors share the demo account: signing out must end only this browser's session.
    await supabase.auth.signOut(isDemo ? { scope: "local" } : undefined);
    forgetDemoStatus();
    resetDraft(); // the half-filled add-company form must not carry over to the next user
    router.push("/");
    router.refresh();
  }

  return (
    <button className={className} onClick={handleSignOut}>
      Sign out
    </button>
  );
}
