import type { Metadata } from "next";
import "./globals.css";
import { RepoPilotProvider } from "@/hooks/useRepoPilot";
import { AppShell } from "@/components/layout/AppShell";

export const metadata: Metadata = {
  title: "RepoPilot — Maintainer Dashboard",
  description: "Policy-controlled GitHub stand-in maintainer dashboard",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="min-h-screen antialiased">
        <RepoPilotProvider>
          <AppShell>{children}</AppShell>
        </RepoPilotProvider>
      </body>
    </html>
  );
}
