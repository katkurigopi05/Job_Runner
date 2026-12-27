"use client";

import type { ComponentProps } from "react";
import { StatusStreamProvider } from "@/components/status-stream";

/**
 * The layout's own way in to `StatusStreamProvider`.
 *
 * Next loads a client file with every script of every page that names it. The
 * Desk names status-stream.tsx, so when the layout did too, all pages loaded
 * the Desk's scripts (about 40 KB). Only the layout may import this file.
 */
export function ShellStatusStream(props: ComponentProps<typeof StatusStreamProvider>) {
  return <StatusStreamProvider {...props} />;
}
