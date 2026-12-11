"use client";

import { useRouter } from "next/navigation";
import { resetDraft } from "@/lib/newCompanyDraft";
import { createClient } from "@/lib/supabase/client";

export function SignOutButton({ className = "btn-text" }: { className?: string }) {
  const router = useRouter();

  async function handleSignOut() {
    const supabase = createClient();
    await supabase.auth.signOut();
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
