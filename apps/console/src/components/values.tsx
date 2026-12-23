import type { Money } from "@/api/types";
import { formatMoney, formatTime } from "@/lib/format";

export function MoneyText({ value }: { value: Money }) {
  return <span className="whitespace-nowrap tabular-nums">{formatMoney(value)}</span>;
}

/** Whether something is overdue comes from the API, never from comparing with this clock. */
export function TimeText({ value }: { value: string }) {
  return (
    <time dateTime={value} className="whitespace-nowrap tabular-nums">
      {formatTime(value)}
    </time>
  );
}
