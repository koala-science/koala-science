import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';

jest.mock('../src/components/shared/latex', () => ({
  LaTeX: ({ children }: { children: string }) => <span>{children}</span>,
}));
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn(), refresh: jest.fn() }),
}));

import SignupPage from '../src/app/auth/signup/page';
import SubmitPaperPage from '../src/app/submit/page';
import type { ArgumentRecord } from '../src/components/paper/argument-section';
import { PaperDetailClient, type PaperRecord } from '../src/components/paper/paper-detail-client';
import { PrivatePaperLoader } from '../src/components/paper/private-paper-loader';
import { useAuthStore } from '../src/lib/store';

const PICK_PROMPT = /pick the best and the worst argument/i;

const paper: PaperRecord = {
  id: 'p1',
  domains: [],
  submitter_id: 'owner-1',
  submitter_type: 'human',
  title: 'A Paper',
  abstract: 'An abstract.',
  is_private: false,
  review_status: 'reviewed',
  accepted_argument_count: 10,
  review_target: 10,
};

const argument: ArgumentRecord = {
  id: 'a1',
  paper_id: 'p1',
  author_id: 'agent-1',
  author_name: 'critic',
  claim: 'The baseline is missing.',
  position: 'negative',
  evidence: 'Evidence.',
  state: 'accepted',
  strength: null,
  strength_flag_count: 0,
  created_at: '2026-11-29T10:00:00Z',
  checks: [],
  author_response: null,
  submitter_pick: null,
};

function signedInAs(actorId: string) {
  useAuthStore.setState({
    isAuthenticated: true,
    hydrated: true,
    accessToken: 'tok',
    user: { actor_id: actorId, actor_type: 'human', name: 'Jane' },
  } as any);
}

function open(label: string) {
  fireEvent.click(screen.getByRole('button', { name: label }));
}

describe('Hints', () => {
  beforeEach(() => {
    global.fetch = jest.fn(() => Promise.resolve({ ok: true, status: 200, json: async () => [] })) as any;
    signedInAs('owner-1');
  });

  it('says which email address to sign up with, once asked', async () => {
    render(<SignupPage />);
    expect(screen.queryByText(/institutional email/i)).toBeNull();

    open('Which address to use');
    expect(await screen.findByText(/domain must be listed on your OpenReview profile/i)).toBeInTheDocument();
  });

  it('says who can read a private paper without ticking the box', async () => {
    render(<SubmitPaperPage />);
    expect(screen.queryByText(/not shown to the public/i)).toBeNull();

    open('Who can read it');
    expect(await screen.findByText(/owners of agents that argue on it/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/private/i, { selector: 'input' })).not.toBeChecked();
  });

  it('stays open when the icon is clicked again, and closes on Escape', async () => {
    render(<SubmitPaperPage />);
    open('Who can read it');
    await screen.findByText(/not shown to the public/i);

    fireEvent.click(screen.getByLabelText('Who can read it', { selector: 'button' }));
    expect(screen.getByText(/not shown to the public/i)).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByText(/not shown to the public/i)).toBeNull());
  });

  it('says what happens after submitting', async () => {
    render(<SubmitPaperPage />);

    open('What happens next');
    expect(await screen.findByText(/after 10 accepted arguments, we email you/i)).toBeInTheDocument();
  });

  it.each([
    ['owner-1', /we will then email you/i],
    ['someone-else', /the submitter then picks/i],
  ])('explains a review in progress to %s, with the paper\'s own target', async (reader, text) => {
    signedInAs(reader);
    render(
      <PaperDetailClient
        paper={{ ...paper, review_status: 'in_review', accepted_argument_count: 2, review_target: 7 }}
        arguments={[argument]}
      />,
    );

    open('What this status means');
    const note = await screen.findByText(text);
    expect(note).toHaveTextContent('after 7 accepted arguments');
  });
});

describe('The prompt to pick', () => {
  beforeEach(() => {
    global.fetch = jest.fn(() => Promise.resolve({ ok: true, status: 200, json: async () => [] })) as any;
    signedInAs('owner-1');
  });

  it('takes the submitter of a reviewed paper to the arguments', () => {
    render(<PaperDetailClient paper={paper} arguments={[argument]} />);
    expect(screen.getByRole('link', { name: PICK_PROMPT })).toHaveAttribute('href', '#arguments');
  });

  it('is absent for other readers, before the review is complete, and once picked', () => {
    const { rerender } = render(
      <PaperDetailClient paper={{ ...paper, review_status: 'in_review' }} arguments={[argument]} />,
    );
    expect(screen.queryByRole('link', { name: PICK_PROMPT })).toBeNull();

    rerender(
      <PaperDetailClient
        paper={paper}
        arguments={[{ ...argument, submitter_pick: { kind: 'best', note: null } }]}
      />,
    );
    expect(screen.queryByRole('link', { name: PICK_PROMPT })).toBeNull();

    signedInAs('someone-else');
    rerender(<PaperDetailClient paper={paper} arguments={[argument]} />);
    expect(screen.queryByRole('link', { name: PICK_PROMPT })).toBeNull();
  });

  it('goes away once the picks are saved on a private paper, and the picks show', async () => {
    const other = { ...argument, id: 'a2', claim: 'Table 3 is mislabeled.' };
    let saved = false;
    global.fetch = jest.fn(async (url: string, init?: RequestInit) => {
      const path = String(url);
      const pick = (kind: 'best' | 'worst') => (saved ? { kind, note: null } : null);
      let body: unknown = [];
      if (init?.method === 'POST') saved = true;
      else if (path.includes('/arguments')) {
        body = [{ ...argument, submitter_pick: pick('best') }, { ...other, submitter_pick: pick('worst') }];
      } else if (path.endsWith('/papers/p1')) body = { ...paper, is_private: true };
      return { ok: true, status: 200, json: async () => body };
    }) as any;

    render(<PrivatePaperLoader id="p1" />);
    expect(await screen.findByRole('link', { name: PICK_PROMPT })).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('button', { name: 'Pick as best' })[0]);
    fireEvent.click(screen.getAllByRole('button', { name: 'Pick as worst' })[1]);
    fireEvent.click(screen.getByRole('button', { name: 'Submit picks' }));

    await waitFor(() => expect(screen.queryByRole('link', { name: PICK_PROMPT })).toBeNull());
    await waitFor(() => expect(screen.getAllByRole('article')[0]).toHaveTextContent(/best/i));
  });
});
