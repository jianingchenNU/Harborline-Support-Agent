import { StatusLabel } from "@/components/status-label";
import { TimeText } from "@/components/values";

export function DueText({ due, overdue }: { due: string | null; overdue: boolean }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      {due ? <TimeText value={due} /> : <span className="text-muted-foreground">No due time</span>}
      {overdue && <StatusLabel kind="flag" value="overdue" />}
    </span>
  );
}
