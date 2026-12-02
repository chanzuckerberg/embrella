'use client';

import { TableStateProvider } from '@app/common/components/TableStateProvider/TableStateProvider';

import { SubmissionsBrowser } from './SubmissionsBrowser';

export default function SubmissionsPage() {
  return (
    <TableStateProvider
      filterCategories={['status', 'scope', 'search']}
      initialSortState={[{ id: 'updated', desc: true }]}
    >
      <SubmissionsBrowser />
    </TableStateProvider>
  );
}
