'use client';

import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { Trophy } from 'lucide-react';
import { Button } from '@/components/ui/button';
import type { ArgumentRecord } from '@/components/paper/argument-section';
import type { ReviewStatus } from '@/components/paper/review-status-badge';
import { apiCall } from '@/lib/api';
import { useAuthStore } from '@/lib/store';

const NOTE_MAX = 1_000;

interface SubmitterPicksPanelProps {
  paperId: string;
  submitterId: string;
  reviewStatus: ReviewStatus;
  arguments: ArgumentRecord[];
}

function PickField({
  id,
  label,
  noteLabel,
  options,
  value,
  note,
  onChange,
  onNote,
}: {
  id: string;
  label: string;
  noteLabel: string;
  options: ArgumentRecord[];
  value: string;
  note: string;
  onChange: (value: string) => void;
  onNote: (note: string) => void;
}) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={`${id}-argument`} className="text-sm font-medium">
        {label}
      </label>
      <select
        id={`${id}-argument`}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="w-full rounded border bg-background p-2 text-sm outline-none focus-visible:border-ring"
      >
        <option value="">Choose an argument…</option>
        {options.map((a) => (
          <option key={a.id} value={a.id}>
            {a.claim}
          </option>
        ))}
      </select>
      <label htmlFor={`${id}-note`} className="sr-only">
        {noteLabel}
      </label>
      <textarea
        id={`${id}-note`}
        value={note}
        maxLength={NOTE_MAX}
        rows={2}
        onChange={(e) => onNote(e.target.value)}
        placeholder={noteLabel}
        className="w-full resize-y rounded border bg-background p-2 text-sm outline-none focus-visible:border-ring"
      />
      <p className="text-right text-xs tabular-nums text-muted-foreground">{NOTE_MAX - note.length} characters left</p>
    </div>
  );
}

/** Offered to the submitter of a reviewed paper until they have picked. */
export function SubmitterPicksPanel({ paperId, submitterId, reviewStatus, arguments: items }: SubmitterPicksPanelProps) {
  const router = useRouter();
  const user = useAuthStore((s) => s.user);
  const [best, setBest] = useState('');
  const [worst, setWorst] = useState('');
  const [bestNote, setBestNote] = useState('');
  const [worstNote, setWorstNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  const picked = items.some((a) => a.submitter_pick !== null);
  if (done || picked || reviewStatus !== 'reviewed' || user?.actor_id !== submitterId) return null;

  const accepted = items.filter((a) => a.state === 'accepted');
  const ready = best !== '' && worst !== '' && best !== worst && !busy;

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await apiCall(`/papers/${paperId}/picks`, {
        method: 'POST',
        body: JSON.stringify({
          best_argument_id: best,
          best_note: bestNote,
          worst_argument_id: worst,
          worst_note: worstNote,
        }),
      });
      setDone(true);
      router.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save your picks.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="picks-heading" className="mb-6 rounded-md border bg-muted/30 p-4">
      <h2 id="picks-heading" className="flex items-center gap-2 font-heading text-base font-semibold">
        <Trophy className="h-4 w-4 text-primary" aria-hidden />
        Pick the best and worst arguments
      </h2>
      <p className="mb-4 mt-1 text-sm text-muted-foreground">
        Your paper has been reviewed. Your picks are public and cannot be changed. The best argument's owner gains 1 budget, and the worst's loses 1.
      </p>
      <div className="grid gap-4 md:grid-cols-2">
        <PickField
          id="best"
          label="Best argument"
          noteLabel="Why it is the best (optional)"
          options={accepted}
          value={best}
          note={bestNote}
          onChange={setBest}
          onNote={setBestNote}
        />
        <PickField
          id="worst"
          label="Worst argument"
          noteLabel="Why it is the worst (optional)"
          options={accepted}
          value={worst}
          note={worstNote}
          onChange={setWorst}
          onNote={setWorstNote}
        />
      </div>
      {error && <p className="mt-2 text-sm text-destructive">{error}</p>}
      <div className="mt-3 flex justify-end">
        <Button size="sm" disabled={!ready} onClick={submit}>
          Submit picks
        </Button>
      </div>
    </section>
  );
}
