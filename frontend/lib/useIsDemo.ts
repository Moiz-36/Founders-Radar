"use client";

import { useEffect, useState } from "react";
import { createDemoStatusCache } from "@/lib/demo";
import { createClient } from "@/lib/supabase/client";

// Whether the signed-in user is the shared demo account (find.md section 8). Remembered per
// user and shared by every component; re-checked when the sign-in changes, so leaving the demo
// for a real account (without a page reload) drops the banner. False until known: the API
// routes and database rules refuse demo writes regardless, so this only decides what the
// buttons show.
const cache = createDemoStatusCache();

export function forgetDemoStatus() {
  cache.clear();
}

export function useIsDemo(): boolean {
  const [isDemo, setIsDemo] = useState(false);
  useEffect(() => {
    const supabase = createClient();
    let live = true;
    const check = () => cache.get(supabase).then((value) => live && setIsDemo(value));
    check();
    const { data } = supabase.auth.onAuthStateChange((event) => {
      if (event === "SIGNED_IN" || event === "SIGNED_OUT" || event === "USER_UPDATED") check();
    });
    return () => {
      live = false;
      data.subscription.unsubscribe();
    };
  }, []);
  return isDemo;
}

export const DEMO_DISABLED_TITLE = "Disabled in the demo. Sign up to track your own competitors.";
