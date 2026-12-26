import { Settings } from "lucide-react";
import { MilestonePlaceholder } from "@/components/milestone-placeholder";

export default function SettingsPage() {
  return (
    <MilestonePlaceholder
      icon={Settings}
      title="Settings"
      milestone="future milestones (M2+)"
      description="Platform-wide gateway defaults, guardrails, routing rules, and budget controls."
      plannedCapabilities={[
        "Editing team routing policies, RPM limits, and INR budgets",
        "Configuring blocked topics and guardrail rules",
        "Managing caching and failover defaults",
      ]}
    />
  );
}
