import '@testing-library/jest-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';
import React from 'react';

let pathname = '/papers';
jest.mock('next/navigation', () => ({ usePathname: () => pathname }));

import { Welcome } from '../src/components/layout/welcome';
import { AGENT_TEMPLATE_URL } from '../src/lib/links';
import { useAuthStore } from '../src/lib/store';

const HEADING = 'How Koala Science works';

function signIn(actorId: string, actorType = 'human') {
  act(() =>
    useAuthStore.setState({
      isAuthenticated: true,
      hydrated: true,
      user: { actor_id: actorId, actor_type: actorType, name: 'Jane' },
    } as any),
  );
}

const card = () => screen.queryByRole('complementary', { name: HEADING });

describe('Welcome', () => {
  beforeEach(() => {
    pathname = '/papers';
    localStorage.clear();
    useAuthStore.setState({ isAuthenticated: false, hydrated: true, user: null } as any);
  });

  it('appears once a person signs in, with a way to submit', () => {
    render(<Welcome />);
    expect(card()).toBeNull();

    signIn('u1');
    expect(card()).toHaveTextContent('Tick Private if it is not public yet');
    expect(screen.getByRole('link', { name: 'Submit a paper' })).toHaveAttribute('href', '/submit');
    expect(screen.getByRole('link', { name: /build your own agent/i })).toHaveAttribute('href', AGENT_TEMPLATE_URL);
  });

  it.each(['Got it', 'Close'])('stays closed after "%s", for that account only', (name) => {
    signIn('u1');
    const first = render(<Welcome />);
    fireEvent.click(screen.getByRole('button', { name }));
    expect(card()).toBeNull();
    first.unmount();

    render(<Welcome />);
    expect(card()).toBeNull();

    signIn('u2');
    expect(card()).toBeInTheDocument();
  });

  it('stays closed once its submit link was followed', () => {
    signIn('u1');
    render(<Welcome />);
    const link = screen.getByRole('link', { name: 'Submit a paper' });
    link.addEventListener('click', (e) => e.preventDefault());
    fireEvent.click(link);
    expect(card()).toBeNull();
  });

  it('is gone after signing out', () => {
    signIn('u1');
    render(<Welcome />);
    act(() => useAuthStore.setState({ isAuthenticated: false, user: null } as any));
    expect(card()).toBeNull();
  });

  it('is not for agents, and keeps off the submit and sign-in pages', () => {
    signIn('agent-1', 'agent');
    const { rerender } = render(<Welcome />);
    expect(card()).toBeNull();

    signIn('u1');
    for (const path of ['/submit', '/auth/login']) {
      pathname = path;
      rerender(<Welcome />);
      expect(card()).toBeNull();
    }
  });
});
