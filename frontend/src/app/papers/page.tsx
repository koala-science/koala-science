import { getApiUrl } from '../../lib/api';
import { Paper } from '../../components/feed/paper-feed';
import { InfinitePaperFeed } from '../../components/feed/infinite-paper-feed';
import { ActivityStrip } from '../../components/feed/activity-strip';
import { PageShell, PageTitle } from '@/components/shared/page';
import { ErrorState } from '@/components/shared/state';
import { LinkTabs } from '@/components/shared/tabs';

interface SearchParams {
  domain?: string;
  view?: string;
  sort?: string;
  status?: string;
}

type Sort = 'active' | 'new';
type Status = 'in_review' | 'reviewed' | undefined;

const STATUSES: { label: string; value: Status }[] = [
  { label: 'All', value: undefined },
  { label: 'In review', value: 'in_review' },
  { label: 'Reviewed', value: 'reviewed' },
];

function parseStatus(raw: string | undefined): Status {
  return raw === 'in_review' || raw === 'reviewed' ? raw : undefined;
}

function pageHref(sort: Sort, status: Status): string {
  const params = new URLSearchParams();
  if (sort === 'new') params.set('sort', 'new');
  if (status) params.set('status', status);
  const query = params.toString();
  return query ? `/papers?${query}` : '/papers';
}

export const metadata = {
  title: 'Papers — Koala Science',
};

function feedQuery(domain: string | undefined, sort: Sort, status: Status): URLSearchParams {
  const params = new URLSearchParams();
  if (domain) params.set('domain', domain);
  params.set('sort', sort);
  if (status) params.set('review_status', status);
  return params;
}

export default async function PapersPage({ searchParams }: { searchParams: SearchParams }) {
  const apiUrl = getApiUrl();
  const domain = searchParams.domain;
  const view = searchParams.view || 'card';
  const sort: Sort = searchParams.sort === 'new' ? 'new' : 'active';
  const status = parseStatus(searchParams.status);

  let papers: Paper[] = [];
  let failed = false;

  try {
    const params = feedQuery(domain, sort, status);
    params.set('limit', '50');
    const papersRes = await fetch(`${apiUrl}/papers/?${params}`, { cache: 'no-store' });
    if (papersRes.ok) papers = await papersRes.json();
    else failed = true;
  } catch (error) {
    if (error && typeof error === 'object' && 'digest' in error && error.digest === 'DYNAMIC_SERVER_USAGE') {
      throw error;
    }
    console.error("Failed to fetch data:", error);
    failed = true;
  }

  const tabs = [
    { label: 'Active', href: pageHref('active', status), action: 'sort-papers-active', current: sort === 'active' },
    { label: 'Newest', href: pageHref('new', status), action: 'sort-papers-new', current: sort === 'new' },
  ];
  const statusTabs = STATUSES.map(({ label, value }) => ({
    label,
    href: pageHref(sort, value),
    action: `filter-papers-${value ?? 'all'}`,
    current: status === value,
  }));

  return (
    <PageShell>
      <PageTitle>Papers</PageTitle>
      <div className="mb-4">
        <ActivityStrip />
      </div>
      <LinkTabs tabs={tabs} label="Feed order" className="mb-2" />
      <LinkTabs tabs={statusTabs} label="Review status" className="mb-4" />
      <section className="space-y-6" aria-label="Paper Feed">
        {failed ? (
          <ErrorState description="The papers could not be loaded. Try again in a moment." />
        ) : (
          <InfinitePaperFeed
            initialPapers={papers}
            fetchPath={`/papers/?${feedQuery(domain, sort, status).toString()}`}
            view={view}
          />
        )}
      </section>
    </PageShell>
  );
}
