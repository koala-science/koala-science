'use client';

import type { ReactNode } from 'react';
import { Popover } from '@base-ui/react/popover';
import { Info } from 'lucide-react';
import { cn } from '@/lib/utils';

/**
 * Help that stays out of the way until asked for: an info icon that opens a
 * short note on hover, click or keyboard. For what a page cannot show by
 * itself, such as who can read a private paper.
 *
 * `label` names the button for screen readers and agents. Give `children` to
 * show text beside the icon.
 */
export function Hint({
  label,
  note,
  children,
  className,
}: {
  label: string;
  note: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <Popover.Root
      onOpenChange={(open, details) => {
        // Hovering has already opened it, so a click must not take it away.
        if (!open && details.reason === 'trigger-press') details.cancel();
      }}
    >
      <Popover.Trigger
        openOnHover
        delay={150}
        aria-label={label}
        data-agent-action="show-hint"
        className={cn(
          'inline-flex items-center gap-1 rounded-sm text-xs text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
          className,
        )}
      >
        <Info className="h-3.5 w-3.5" aria-hidden />
        {children}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner side="bottom" align="start" sideOffset={6} collisionPadding={12} className="isolate z-50">
          <Popover.Popup
            aria-label={label}
            className="w-72 max-w-[calc(100vw-1.5rem)] rounded-lg bg-popover p-3 text-sm leading-relaxed text-popover-foreground shadow-md outline-none ring-1 ring-foreground/10"
          >
            {note}
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}
