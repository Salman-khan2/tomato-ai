"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Cpu,
  Database,
  FileCode2,
  FlaskConical,
  LayoutDashboard,
  MessageSquareHeart,
  ScrollText,
  Settings,
  ShieldCheck,
  Users,
  Wallet,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";

const NAV_ITEMS = [
  { href: "/", label: "Overview", icon: LayoutDashboard, status: "live" as const },
  { href: "/teams", label: "Teams & Keys", icon: Users, status: "live" as const },
  { href: "/budgets", label: "Budgets & Usage", icon: Wallet, status: "live" as const },
  { href: "/cache", label: "Semantic Cache", icon: Database, status: "live" as const },
  { href: "/guardrails", label: "Guardrails", icon: ShieldCheck, status: "live" as const },
  { href: "/providers", label: "Providers", icon: Cpu, status: "live" as const },
  { href: "/observability", label: "Observability", icon: ScrollText, status: "live" as const },
  { href: "/prompts", label: "Prompts", icon: FileCode2, status: "live" as const },
  { href: "/evaluations", label: "Evaluations", icon: FlaskConical, status: "live" as const },
  { href: "/refund-agent", label: "Refund Agent", icon: MessageSquareHeart, status: "live" as const },
  { href: "/settings", label: "Settings", icon: Settings, status: "soon" as const },
];

interface SidebarProps {
  open: boolean;
  onClose: () => void;
}

export function Sidebar({ open, onClose }: SidebarProps) {
  const pathname = usePathname();

  return (
    <>
      {open ? (
        <div
          className="fixed inset-0 z-30 bg-black/40 lg:hidden"
          onClick={onClose}
          aria-hidden="true"
        />
      ) : null}

      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-40 flex w-64 flex-col border-r bg-card transition-transform duration-200 lg:static lg:translate-x-0",
          open ? "translate-x-0" : "-translate-x-full"
        )}
      >
        <div className="flex h-16 items-center justify-between border-b px-5">
          <Link href="/" className="flex items-center gap-2.5" onClick={onClose}>
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
              <Activity className="h-4 w-4" aria-hidden="true" />
            </div>
            <div className="leading-tight">
              <p className="text-sm font-semibold tracking-tight">Tomato AI</p>
              <p className="text-[11px] text-muted-foreground">LLM Gateway Platform</p>
            </div>
          </Link>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-muted-foreground hover:bg-accent lg:hidden"
            aria-label="Close navigation"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <nav className="flex-1 space-y-1 p-3" aria-label="Primary navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active =
              item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={onClose}
                className={cn(
                  "flex items-center justify-between rounded-md px-3 py-2 text-sm font-medium transition-colors",
                  active
                    ? "bg-primary/10 text-primary"
                    : "text-muted-foreground hover:bg-accent hover:text-foreground"
                )}
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                  {item.label}
                </span>
                {item.status === "soon" ? (
                  <Badge variant="outline" className="px-1.5 py-0 text-[10px]">
                    Soon
                  </Badge>
                ) : null}
              </Link>
            );
          })}
        </nav>

        <div className="border-t p-4">
          <div className="rounded-md bg-muted/60 px-3 py-2.5 text-xs">
            <p className="font-medium text-foreground">Milestone 8</p>
            <p className="mt-0.5 text-muted-foreground">Refund Agent</p>
          </div>
        </div>
      </aside>
    </>
  );
}
