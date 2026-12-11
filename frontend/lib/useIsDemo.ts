"use client";

import { useEffect, useState } from "react";
import { loadIsDemo } from "@/lib/demo";
import { createClient } from "@/lib/supabase/client";

// Whether the signed-in user is the shared demo account (find.md section 8). Looked up once per
// page load and shared by every component. False until known: the API routes and database
// rules refuse demo writes regardless, so this only decides what the buttons show.
let cached: Promise<boolean> | null = null;

export function forgetDemoStatus() {
  cached = null;
}

export function useIsDemo(): boolean {
  const [isDemo, setIsDemo] = useState(false);
  useEffect(() => {
    cached ??= loadIsDemo(createClient()).catch(() => false);
    let live = true;
    cached.then((value) => live && setIsDemo(value));
    return () => {
      live = false;
    };
  }, []);
  return isDemo;
}

export const DEMO_DISABLED_TITLE = "Disabled in the demo. Sign up to track your own competitors.";
