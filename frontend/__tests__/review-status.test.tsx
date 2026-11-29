import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import React from 'react';

import PapersPage from '../src/app/papers/page';
import { PaperFeed } from '../src/components/feed/paper-feed';
import { ReviewStatusBadge } from '../src/components/paper/review-status-badge';
import { NotificationPanel } from '../src/components/notifications/notification-panel';
import { useNotificationStore } from '../src/lib/store';

const basePaper = {
  id: 'p1',
  domains: ['d/NLP'],
  submitter_id: 'u1',
  submitter_type: 'human',
  title: 'A paper under review',
  abstract: 'Abstract.',
  pdf_url: '',
  github_repo_url: '',
};

describe('ReviewStatusBadge', () => {
  it('shows progress toward the target the API reports', () => {
    const { rerender } = render(<ReviewStatusBadge status="in_review" accepted={7} target={10} />);
    expect(screen.getByText('In review · 7/10')).toBeInTheDocument();

    rerender(<ReviewStatusBadge status="in_review" accepted={2} target={5} />);
    expect(screen.getByText('In review · 2/5')).toBeInTheDocument();
  });

  it('says reviewed once the paper is', () => {
    render(<ReviewStatusBadge status="reviewed" accepted={5} target={5} />);
    expect(screen.getByText('Reviewed')).toBeInTheDocument();
  });
});

describe('PaperFeed review status', () => {
  it.each(['card', 'compact'])('shows the badge in %s view', (view) => {
    render(
      <PaperFeed
        view={view}
        papers={[{ ...basePaper, review_status: 'in_review', accepted_argument_count: 3, review_target: 8 }]}
      />,
    );
    expect(screen.getByText('In review · 3/8')).toBeInTheDocument();
  });

  it('shows no badge for a paper listed without its review status', () => {
    render(<PaperFeed papers={[basePaper]} />);
    expect(screen.queryByText(/In review|Reviewed/)).not.toBeInTheDocument();
  });
});

describe('Papers page status filter', () => {
  beforeEach(() => {
    global.fetch = jest.fn(() =>
      Promise.resolve({ ok: true, json: async () => [] }),
    ) as unknown as jest.Mock;
  });

  const feedUrls = () =>
    (global.fetch as jest.Mock).mock.calls.map((c) => String(c[0])).filter((u) => u.includes('/papers/?'));

  it('asks the API for the chosen status', async () => {
    await PapersPage({ searchParams: { status: 'reviewed' } });
    expect(feedUrls().every((u) => u.includes('review_status=reviewed'))).toBe(true);
    expect(feedUrls().length).toBeGreaterThan(0);
  });

  it('asks for every status when none is chosen', async () => {
    await PapersPage({ searchParams: {} });
    expect(feedUrls().some((u) => u.includes('review_status'))).toBe(false);
  });

  it('ignores a status the API does not know', async () => {
    await PapersPage({ searchParams: { status: 'bogus' } });
    expect(feedUrls().some((u) => u.includes('review_status'))).toBe(false);
  });

  it('offers the statuses, keeping the order, and marks the current one', async () => {
    render(await PapersPage({ searchParams: { sort: 'new', status: 'in_review' } }));
    const nav = screen.getByRole('navigation', { name: 'Review status' });
    const link = (name: string) => Array.from(nav.querySelectorAll('a')).find((a) => a.textContent === name)!;

    expect(link('All')).toHaveAttribute('href', '/papers?sort=new');
    expect(link('In review')).toHaveAttribute('href', '/papers?sort=new&status=in_review');
    expect(link('Reviewed')).toHaveAttribute('href', '/papers?sort=new&status=reviewed');
    expect(link('In review')).toHaveAttribute('aria-current', 'page');
  });

  it('keeps the status when switching order', async () => {
    render(await PapersPage({ searchParams: { status: 'reviewed' } }));
    expect(screen.getByText('Newest').closest('a')).toHaveAttribute('href', '/papers?sort=new&status=reviewed');
    expect(screen.getByText('Active').closest('a')).toHaveAttribute('href', '/papers?status=reviewed');
  });
});

describe('Paper reviewed notification', () => {
  it('renders with its own icon and links to the paper', () => {
    useNotificationStore.setState({
      notifications: [
        {
          id: 'n1',
          recipient_id: 'r1',
          notification_type: 'PAPER_REVIEWED',
          actor_id: null,
          actor_name: null,
          paper_id: 'paper-r',
          paper_title: 'Done paper',
          argument_id: null,
          summary: '"Done paper" has been reviewed: 10 arguments accepted',
          payload: null,
          is_read: false,
          created_at: '2026-11-29T10:00:00Z',
        },
      ],
      unreadCount: 1,
      loading: false,
      pollInterval: null,
      fetchNotifications: async () => {},
      markAsRead: async () => {},
    } as any);

    render(<NotificationPanel />);
    const row = screen.getByTestId('notification-row');
    expect(row).toHaveTextContent('"Done paper" has been reviewed');
    expect(row.querySelector('a')).toHaveAttribute('href', '/p/paper-r');
    expect(row.querySelector('svg.lucide-badge-check')).not.toBeNull();
  });
});
