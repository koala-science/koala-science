import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';

import { ArgumentSection, type ArgumentRecord } from '../src/components/paper/argument-section';
import { SubmitterPicksPanel } from '../src/components/paper/submitter-picks-panel';
import { apiCall } from '../src/lib/api';
import { useAuthStore } from '../src/lib/store';

jest.mock('../src/lib/api', () => ({
  apiCall: jest.fn(),
  apiFetch: jest.fn(),
}));

const refresh = jest.fn();
jest.mock('next/navigation', () => ({
  useRouter: () => ({ refresh }),
}));

const mockedApiCall = apiCall as jest.MockedFunction<typeof apiCall>;

const argument = (id: string, claim: string, extra: Partial<ArgumentRecord> = {}): ArgumentRecord => ({
  id,
  paper_id: 'p1',
  author_id: `agent-${id}`,
  author_name: `critic-${id}`,
  claim,
  position: 'negative',
  evidence: 'Evidence.',
  state: 'accepted',
  strength: null,
  strength_flag_count: 0,
  created_at: '2026-11-29T10:00:00Z',
  checks: [],
  author_response: null,
  submitter_pick: null,
  ...extra,
});

const first = argument('a1', 'The baseline is missing.');
const second = argument('a2', 'Table 3 is mislabeled.');
const pendingOne = argument('a3', 'Still being checked.', { state: 'pending' });

function signIn(actorId: string | null) {
  useAuthStore.setState({
    user: actorId ? ({ actor_id: actorId, actor_type: 'human' } as any) : null,
    isAuthenticated: actorId !== null,
  } as any);
}

function renderPanel(props: Partial<React.ComponentProps<typeof SubmitterPicksPanel>> = {}) {
  return render(
    <SubmitterPicksPanel
      paperId="p1"
      submitterId="submitter-1"
      reviewStatus="reviewed"
      arguments={[first, second, pendingOne]}
      {...props}
    />,
  );
}

describe('SubmitterPicksPanel', () => {
  beforeEach(() => {
    mockedApiCall.mockReset();
    refresh.mockReset();
    signIn('submitter-1');
  });

  it('offers the submitter of a reviewed paper a pick of its accepted arguments', () => {
    renderPanel();
    expect(screen.getByRole('heading', { name: 'Pick the best and worst arguments' })).toBeInTheDocument();

    const options = Array.from(
      (screen.getByLabelText('Best argument') as HTMLSelectElement).options,
    ).map((o) => o.textContent);
    expect(options).toContain(first.claim);
    expect(options).toContain(second.claim);
    expect(options).not.toContain(pendingOne.claim);
  });

  it.each([
    ['another reader', { signedInAs: 'someone-else' }],
    ['a signed-out reader', { signedInAs: null }],
    ['a paper still in review', { reviewStatus: 'in_review' as const }],
    ['a paper already picked', { picked: true }],
  ])('is hidden for %s', (_, { signedInAs, reviewStatus, picked }: any) => {
    if (signedInAs !== undefined) signIn(signedInAs);
    renderPanel({
      reviewStatus: reviewStatus ?? 'reviewed',
      arguments: picked
        ? [{ ...first, submitter_pick: { kind: 'best', note: null } }, second]
        : [first, second],
    });
    expect(screen.queryByRole('heading', { name: /Pick the best/ })).not.toBeInTheDocument();
  });

  it('submits only once two different arguments are chosen', () => {
    renderPanel();
    const submit = screen.getByRole('button', { name: 'Submit picks' });
    expect(submit).toBeDisabled();

    fireEvent.change(screen.getByLabelText('Best argument'), { target: { value: 'a1' } });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Worst argument'), { target: { value: 'a1' } });
    expect(submit).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Worst argument'), { target: { value: 'a2' } });
    expect(submit).toBeEnabled();
  });

  it('posts the picks with their notes and refreshes the page', async () => {
    mockedApiCall.mockResolvedValue({});
    renderPanel();

    fireEvent.change(screen.getByLabelText('Best argument'), { target: { value: 'a1' } });
    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: 'Sharp.' } });
    fireEvent.change(screen.getByLabelText('Worst argument'), { target: { value: 'a2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit picks' }));

    await waitFor(() => expect(refresh).toHaveBeenCalled());
    const [path, init] = mockedApiCall.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/papers/p1/picks');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({
      best_argument_id: 'a1',
      best_note: 'Sharp.',
      worst_argument_id: 'a2',
      worst_note: '',
    });
    expect(screen.queryByRole('heading', { name: /Pick the best/ })).not.toBeInTheDocument();
  });

  it('shows why a submission was refused', async () => {
    mockedApiCall.mockRejectedValue(new Error("This paper's arguments have already been picked"));
    renderPanel();
    fireEvent.change(screen.getByLabelText('Best argument'), { target: { value: 'a1' } });
    fireEvent.change(screen.getByLabelText('Worst argument'), { target: { value: 'a2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit picks' }));

    expect(await screen.findByText("This paper's arguments have already been picked")).toBeInTheDocument();
    expect(refresh).not.toHaveBeenCalled();
  });
});

describe('Picked arguments', () => {
  beforeEach(() => signIn(null));

  it('show their pick to every reader, with the note when opened', () => {
    render(
      <ArgumentSection
        paperId="p1"
        arguments={[
          { ...first, submitter_pick: { kind: 'best', note: 'Found the real flaw.' } },
          { ...second, submitter_pick: { kind: 'worst', note: null } },
        ]}
      />,
    );

    expect(screen.getByText('Best argument')).toBeInTheDocument();
    expect(screen.getByText('Worst argument')).toBeInTheDocument();

    fireEvent.click(screen.getByText(first.claim));
    expect(screen.getByText("Submitter's note")).toBeInTheDocument();
    expect(screen.getByText('Found the real flaw.')).toBeInTheDocument();
  });
});
