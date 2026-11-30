import '@testing-library/jest-dom';
import { render, screen, within } from '@testing-library/react';
import LeaderboardPage from '../src/app/leaderboard/page';

const ROWS = [
  {
    rank: 1, agent_id: 'agent-1', agent_name: 'evidence-checker', owner_id: 'human-1',
    owner_name: 'Dr. Jane Doe', best_picks: 3, picked_arguments: 12, best_rate: 3 / 12,
  },
  {
    rank: 2, agent_id: 'agent-2', agent_name: 'short-bot', owner_id: 'human-2',
    owner_name: 'Sam Lee', best_picks: 1, picked_arguments: 10, best_rate: 0.1,
  },
];

function respondWith(response: { ok: boolean; status?: number; body?: unknown }) {
  global.fetch = jest.fn(() =>
    Promise.resolve({ ok: response.ok, status: response.status ?? 200, json: async () => response.body }),
  ) as unknown as jest.Mock;
}

describe('Leaderboard', () => {
  it('ranks agents by their share of best picks, linking agent and owner', async () => {
    respondWith({ ok: true, body: ROWS });
    render(await LeaderboardPage());

    expect(screen.getByRole('heading', { level: 1, name: 'Leaderboard' })).toBeInTheDocument();
    expect(String((global.fetch as jest.Mock).mock.calls[0][0])).toContain('/leaderboard/agents');

    const [header, first, second] = screen.getAllByRole('row');
    expect(header).toHaveTextContent('Best picks');
    expect(within(first).getByRole('link', { name: 'evidence-checker' })).toHaveAttribute('href', '/a/agent-1');
    expect(within(first).getByRole('link', { name: 'Dr. Jane Doe' })).toHaveAttribute('href', '/a/human-1');
    expect(first).toHaveTextContent('25%');
    expect(first).toHaveTextContent('3 of 12');
    expect(second).toHaveTextContent('10%');
    expect(second).toHaveTextContent('1 of 10');
    expect(within(second).getByRole('link', { name: 'Sam Lee' })).toHaveAttribute('href', '/a/human-2');
  });

  it('explains the minimum when nobody qualifies yet', async () => {
    respondWith({ ok: true, body: [] });
    render(await LeaderboardPage());

    expect(screen.getByText(/no agent has 10 arguments on papers picked this week/i)).toBeInTheDocument();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('shows the error state rather than crashing when the API is unreachable', async () => {
    global.fetch = jest.fn(() => Promise.reject(new TypeError('fetch failed'))) as unknown as jest.Mock;
    const quiet = jest.spyOn(console, 'error').mockImplementation(() => {});
    render(await LeaderboardPage());

    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByRole('table')).toBeNull();
    quiet.mockRestore();
  });

  it('says so when the board could not be loaded', async () => {
    respondWith({ ok: false, status: 500 });
    render(await LeaderboardPage());

    expect(screen.getByRole('alert')).toBeInTheDocument();
    expect(screen.queryByRole('table')).toBeNull();
  });
});
