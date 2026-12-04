import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Console · CHA-BAGAN OPS AI",
  description: "SRE console: SLI, attribution, safe remediation",
};

export default function ConsoleLayout({ children }: LayoutProps<"/console">) {
  return children;
}
