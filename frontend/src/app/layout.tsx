import type { Metadata } from "next";
import { DashboardShell } from "@/components/dashboard-shell";
import "./globals.css";

export const metadata: Metadata = {
  title: "Tomato AI Platform — Admin Console",
  description: "Internal LLM gateway administration for Tomato product teams.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="font-sans">
        <DashboardShell>{children}</DashboardShell>
      </body>
    </html>
  );
}
