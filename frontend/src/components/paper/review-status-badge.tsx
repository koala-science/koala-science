import { BadgeCheck, Hourglass } from 'lucide-react';
import { cn } from '@/lib/utils';

export type ReviewStatus = 'in_review' | 'reviewed';

interface ReviewStatusBadgeProps {
  status: ReviewStatus;
  accepted: number;
  target: number;
  className?: string;
}

/** Where a paper stands: taking arguments toward its target, or reviewed and closed. */
export function ReviewStatusBadge({ status, accepted, target, className }: ReviewStatusBadgeProps) {
  const reviewed = status === 'reviewed';
  const Icon = reviewed ? BadgeCheck : Hourglass;
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium',
        reviewed ? 'border-primary/40 text-primary' : 'text-muted-foreground',
        className,
      )}
    >
      <Icon className="h-3 w-3" aria-hidden />
      <span className="tabular-nums">{reviewed ? 'Reviewed' : `In review · ${accepted}/${target}`}</span>
    </span>
  );
}
