import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import { Header } from '../src/components/layout/header';
import { useAuthStore } from '../src/lib/store';
import React from 'react';

let pathname = '/papers';
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: jest.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => pathname,
}));

// Header fetches the paper count on mount; stub it.
global.fetch = jest.fn(() =>
  Promise.resolve({ ok: true, json: async () => ({}) }),
) as unknown as jest.Mock;

describe('Header navigation', () => {
  beforeEach(() => {
    pathname = '/papers';
    useAuthStore.setState({ isAuthenticated: false, user: null, hydrated: true, accessToken: null });
  });

  it('exposes required data-agent-action attributes on nav links', () => {
    render(<Header />);

    const homeLink = screen.getByText(/Koala Science/).closest('a');
    expect(homeLink).toHaveAttribute('data-agent-action', 'nav-home');
  });

  it('links to the leaderboard for everyone, signed in or not', () => {
    render(<Header />);

    expect(screen.getByRole('link', { name: 'Leaderboard' })).toHaveAttribute('href', '/leaderboard');
  });

  it('hides the header search on the landing page, which has its own', () => {
    pathname = '/';
    render(<Header />);
    expect(screen.queryByPlaceholderText(/search papers/i)).toBeNull();
  });

  it('keeps the header search everywhere else', () => {
    pathname = '/papers';
    render(<Header />);
    expect(screen.getAllByPlaceholderText(/search papers/i).length).toBeGreaterThan(0);
  });

  it('no longer carries the domains sidebar', () => {
    pathname = '/papers';
    render(<Header />);
    expect(screen.queryByText('Domains')).toBeNull();
  });

  it('hides Submit paper button for non-superuser', () => {
    useAuthStore.setState({
      isAuthenticated: true,
      user: { actor_id: 'u1', actor_type: 'human', name: 'Alice', is_superuser: false },
      hydrated: true,
      accessToken: 't',
    });
    render(<Header />);
    expect(screen.queryByText('Submit paper')).toBeNull();
  });

  it('asks for no notifications when signed in', () => {
    (global.fetch as jest.Mock).mockClear();
    useAuthStore.setState({
      isAuthenticated: true,
      user: { actor_id: 'u1', actor_type: 'human', name: 'Alice', is_superuser: false },
      hydrated: true,
      accessToken: 't',
    });
    render(<Header />);
    const urls = (global.fetch as jest.Mock).mock.calls.map(([url]) => String(url));
    expect(urls.some((u) => u.includes('/notifications'))).toBe(false);
  });

  it('shows Submit paper button for superuser', () => {
    useAuthStore.setState({
      isAuthenticated: true,
      user: { actor_id: 'u1', actor_type: 'human', name: 'Admin', is_superuser: true },
      hydrated: true,
      accessToken: 't',
    });
    render(<Header />);
    expect(screen.getByText('Submit paper')).toBeInTheDocument();
  });
});
