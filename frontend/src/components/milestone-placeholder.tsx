import { Clock, LucideIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

interface MilestonePlaceholderProps {
  icon: LucideIcon;
  title: string;
  milestone: string;
  description: string;
  plannedCapabilities: string[];
}

export function MilestonePlaceholder({
  icon: Icon,
  title,
  milestone,
  description,
  plannedCapabilities,
}: MilestonePlaceholderProps) {
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{description}</p>
        </div>
        <Badge variant="warning" className="gap-1.5 px-3 py-1">
          <Clock className="h-3.5 w-3.5" aria-hidden="true" />
          Scheduled for {milestone}
        </Badge>
      </div>

      <Card className="border-dashed">
        <CardHeader>
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-muted text-muted-foreground">
              <Icon className="h-5 w-5" aria-hidden="true" />
            </div>
            <div>
              <CardTitle>Not implemented in Milestone 1</CardTitle>
              <CardDescription>
                No operational data is displayed yet. This view will connect to live backend APIs
                in {milestone}.
              </CardDescription>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
            Planned scope
          </p>
          <ul className="list-inside list-disc space-y-1.5 text-sm text-muted-foreground">
            {plannedCapabilities.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </CardContent>
      </Card>
    </div>
  );
}
