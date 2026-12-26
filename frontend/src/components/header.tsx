"use client";

import { Menu } from "lucide-react";
import { Badge } from "@/components/ui/badge";

interface HeaderProps {
  onOpenMenu: () => void;
}

export function Header({ onOpenMenu }: HeaderProps) {
  return (
    <header className="sticky top-0 z-20 flex h-16 items-center justify-between border-b bg-card/95 px-4 backdrop-blur lg:px-8">
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onOpenMenu}
          className="rounded-md p-2 text-muted-foreground hover:bg-accent lg:hidden"
          aria-label="Open navigation"
        >
          <Menu className="h-5 w-5" />
        </button>
        <div className="hidden sm:block">
          <p className="text-sm font-medium text-foreground">Internal Admin Console</p>
          <p className="text-xs text-muted-foreground">
            OpenAI-compatible gateway for 40 product teams
          </p>
        </div>
      </div>

      <div className="flex items-center gap-2">
        <Badge variant="secondary">v0.1.0 (M1)</Badge>
      </div>
    </header>
  );
}
