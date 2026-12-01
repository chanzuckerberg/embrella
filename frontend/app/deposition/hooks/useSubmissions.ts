import { useQuery } from '@tanstack/react-query';

import { fetchSubmissionCounts, fetchSubmissions } from '../services/depositionApi';
import { depositionKeys } from '../queryKeys';
import type { SubmissionCounts, SubmissionList } from '../types';

// Loads everything, for the reservation picker. The list page pages through EntityTable instead.
export function useSubmissions(scope?: 'mine') {
  return useQuery<SubmissionList>({
    queryKey: depositionKeys.submissions(scope),
    queryFn: () => fetchSubmissions(scope),
  });
}

export function useSubmissionCounts(scope?: 'mine') {
  return useQuery<SubmissionCounts>({
    queryKey: [...depositionKeys.submissionsRoot(), 'counts', scope ?? 'all'],
    queryFn: () => fetchSubmissionCounts(scope),
  });
}
