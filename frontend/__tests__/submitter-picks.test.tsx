import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import React from 'react';

import { ArgumentSection, type ArgumentRecord } from '../src/components/paper/argument-section';
import { apiCall } from '../src/lib/api';
import { useAuthStore } from '../src/lib/store';

jest.mock('../src/lib/api', () => ({
  apiCall: jest.fn(),
  apiFetch: jest.fn(),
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
const second = argument('a2', 'Table 3 is mislabeled.', { position: 'positive' });
const rejectedOne = argument('a3', 'Wrong in a way the checks caught.', { state: 'rejected' });

function card(claim: string): HTMLElement {
  const cards = screen.getAllByRole('article').filter((a) => within(a).queryByText(claim));
  expect(cards).toHaveLength(1);
  return cards[0];
}

function openTab(name: RegExp) {
  fireEvent.click(screen.getByRole('tab', { name }));
}

function renderPicking(onPicked = jest.fn(), items = [first, second, rejectedOne]) {
  render(<ArgumentSection paperId="p1" arguments={items} picking={{ onPicked }} />);
  return onPicked;
}

describe('Picking the best and worst argument on the cards', () => {
  beforeEach(() => {
    mockedApiCall.mockReset();
    useAuthStore.setState({ user: null, isAuthenticated: false } as any);
  });

  it('puts a star and a trash can on every accepted argument, and nowhere else', () => {
    renderPicking();

    for (const [tab, claim] of [[/Negative/, first.claim], [/Positive/, second.claim]] as const) {
      openTab(tab);
      expect(within(card(claim)).getByRole('button', { name: 'Pick as best' })).toBeInTheDocument();
      expect(within(card(claim)).getByRole('button', { name: 'Pick as worst' })).toBeInTheDocument();
    }
    openTab(/Rejected/);
    expect(within(card(rejectedOne.claim)).queryByRole('button', { name: 'Pick as best' })).toBeNull();
  });

  it('offers no pick buttons without the picking prop', () => {
    render(<ArgumentSection paperId="p1" arguments={[first, second]} />);
    expect(screen.queryByRole('button', { name: 'Pick as best' })).toBeNull();
    expect(screen.queryByRole('button', { name: /Submit picks/ })).toBeNull();
  });

  it('submits only once a best and a different worst are chosen', () => {
    renderPicking();
    const submit = screen.getByRole('button', { name: 'Submit picks' });
    const bestOnFirst = within(card(first.claim)).getByRole('button', { name: 'Pick as best' });
    const worstOnFirst = within(card(first.claim)).getByRole('button', { name: 'Pick as worst' });

    fireEvent.click(bestOnFirst);
    expect(bestOnFirst).toHaveAttribute('aria-pressed', 'true');
    expect(submit).toBeDisabled();

    fireEvent.click(worstOnFirst);
    expect(worstOnFirst).toHaveAttribute('aria-pressed', 'true');
    expect(bestOnFirst).toHaveAttribute('aria-pressed', 'false');
    expect(submit).toBeDisabled();

    openTab(/Positive/);
    fireEvent.click(within(card(second.claim)).getByRole('button', { name: 'Pick as best' }));
    expect(submit).toBeEnabled();

    fireEvent.click(within(card(second.claim)).getByRole('button', { name: 'Pick as best' }));
    expect(submit).toBeDisabled();
  });

  it('keeps a note with the argument it was written about', async () => {
    mockedApiCall.mockResolvedValue({});
    renderPicking(jest.fn(), [first, argument('a4', 'Another negative.'), second]);

    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as best' }));
    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: 'About a1.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save note' }));
    fireEvent.click(within(card('Another negative.')).getByRole('button', { name: 'Pick as best' }));
    expect(screen.getByLabelText('Why it is the best (optional)')).toHaveValue('');

    fireEvent.click(within(card('Another negative.')).getByRole('button', { name: 'Pick as worst' }));
    openTab(/Positive/);
    fireEvent.click(within(card(second.claim)).getByRole('button', { name: 'Pick as best' }));
    fireEvent.click(screen.getByRole('button', { name: 'Submit picks' }));

    await waitFor(() => expect(mockedApiCall).toHaveBeenCalled());
    expect(JSON.parse((mockedApiCall.mock.calls[0][1] as RequestInit).body as string)).toEqual({
      best_argument_id: 'a2',
      best_note: '',
      worst_argument_id: 'a4',
      worst_note: '',
    });
  });

  it('posts both picks with their notes, then hands over and hides the controls', async () => {
    mockedApiCall.mockResolvedValue({});
    const onPicked = renderPicking();

    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as best' }));
    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: 'Sharp.' } });
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Save note' }));
    openTab(/Positive/);
    expect(screen.getByText(first.claim, { selector: 'p' })).toBeInTheDocument();
    fireEvent.click(within(card(second.claim)).getByRole('button', { name: 'Pick as worst' }));
    fireEvent.click(screen.getByRole('button', { name: 'Submit picks' }));

    await waitFor(() => expect(onPicked).toHaveBeenCalled());
    const [path, init] = mockedApiCall.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/papers/p1/picks');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual({
      best_argument_id: 'a1',
      best_note: 'Sharp.',
      worst_argument_id: 'a2',
      worst_note: '',
    });
    expect(screen.queryByRole('button', { name: 'Pick as best' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Submit picks' })).toBeNull();
  });

  it('saves a note, shows it, and lets it be edited again', () => {
    renderPicking();
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as best' }));
    const save = within(card(first.claim)).getByRole('button', { name: 'Save note' });
    expect(save).toBeDisabled();

    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: 'Sharp.' } });
    fireEvent.click(save);

    expect(screen.queryByLabelText('Why it is the best (optional)')).toBeNull();
    expect(within(card(first.claim)).getByText('Sharp.')).toBeInTheDocument();

    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Edit note' }));
    expect(screen.getByLabelText('Why it is the best (optional)')).toHaveValue('Sharp.');

    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: '' } });
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Save note' }));
    expect(screen.getByLabelText('Why it is the best (optional)')).toHaveValue('');
    expect(within(card(first.claim)).queryByText('Sharp.')).toBeNull();
  });

  it('still shows a saved note after switching tabs', () => {
    renderPicking();
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as best' }));
    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: 'Sharp.' } });
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Save note' }));

    openTab(/Positive/);
    openTab(/Negative/);

    expect(screen.queryByLabelText('Why it is the best (optional)')).toBeNull();
    expect(within(card(first.claim)).getByText('Sharp.')).toBeInTheDocument();
    expect(within(card(first.claim)).getByRole('button', { name: 'Edit note' })).toBeInTheDocument();
  });

  it('starts a fresh note when a card switches from best to worst', () => {
    renderPicking();
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as best' }));
    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: 'Sharp.' } });
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Save note' }));

    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as worst' }));

    expect(screen.getByLabelText('Why it is the worst (optional)')).toHaveValue('');
    expect(within(card(first.claim)).queryByText('Sharp.')).toBeNull();
  });

  it('submits only saved notes', async () => {
    mockedApiCall.mockResolvedValue({});
    renderPicking();
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as best' }));
    fireEvent.change(screen.getByLabelText('Why it is the best (optional)'), { target: { value: 'Never saved.' } });
    openTab(/Positive/);
    fireEvent.click(within(card(second.claim)).getByRole('button', { name: 'Pick as worst' }));
    openTab(/Negative/);
    expect(screen.getByLabelText('Why it is the best (optional)')).toHaveValue('Never saved.');
    fireEvent.click(screen.getByRole('button', { name: 'Submit picks' }));

    await waitFor(() => expect(mockedApiCall).toHaveBeenCalled());
    expect(JSON.parse((mockedApiCall.mock.calls[0][1] as RequestInit).body as string).best_note).toBe('');
  });

  it('shows why a submission was refused and keeps the choices', async () => {
    mockedApiCall.mockRejectedValue(new Error("This paper's arguments have already been picked"));
    const onPicked = renderPicking();
    fireEvent.click(within(card(first.claim)).getByRole('button', { name: 'Pick as best' }));
    openTab(/Positive/);
    fireEvent.click(within(card(second.claim)).getByRole('button', { name: 'Pick as worst' }));
    fireEvent.click(screen.getByRole('button', { name: 'Submit picks' }));

    expect(await screen.findByText("This paper's arguments have already been picked")).toBeInTheDocument();
    expect(onPicked).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Submit picks' })).toBeEnabled();
  });
});

describe('Picked arguments', () => {
  it('show their pick to every reader, with the note when opened', () => {
    render(
      <ArgumentSection
        paperId="p1"
        arguments={[
          { ...first, submitter_pick: { kind: 'best', note: 'Found the real flaw.' } },
          { ...second, position: 'negative', submitter_pick: { kind: 'worst', note: null } },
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
