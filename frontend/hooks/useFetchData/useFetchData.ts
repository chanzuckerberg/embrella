// TODO: Replace useFetchData with @tanstack/react-query useQuery — this hook is redundant now that React Query is adopted (see useExternalResources.ts for pattern)
import { useEffect, useMemo, useState, useCallback } from 'react';
import { getRequestURL } from '@app/common/queries/utils';
import { fetchResource } from '@app/common/queries/fetchResource';
import { DJANGO_URL } from '@app/common/constants/api';

interface UseFetchData<D> {
  data?: D;
  isSuccess: boolean;
  refetch: () => void;
}

export const useFetchData = <D>(
  relativeURL: string,
  searchParam: Record<string, unknown> = {},
  shouldFetch: boolean = true
): UseFetchData<D> => {
  const [dataState, setDataState] = useState<{ data?: D; isSuccess: boolean }>({
    isSuccess: false,
  });
  const [refetchTrigger, setRefetchTrigger] = useState(0);
  const requestURL = useMemo(() => getRequestURL(DJANGO_URL, relativeURL, searchParam), [relativeURL, searchParam]);

  const refetch = useCallback(() => {
    setRefetchTrigger((prev) => prev + 1);
  }, []);

  useEffect(() => {
    if (!shouldFetch || !relativeURL) return;
    // Ignore a superseded request so a slow earlier response can't overwrite a newer one's data.
    let stale = false;

    (async (): Promise<D> => {
      setDataState((d) => ({
        ...d,
        isSuccess: false,
      }));
      const res = await fetchResource(requestURL);
      // fetchResource handles 401 redirects automatically
      if (res.status === 200) {
        return await res.json();
      }
      throw new Error(`Received ${res.status} response`);
    })()
      .then((data) => {
        if (!stale) setDataState({ data, isSuccess: true });
      })
      .catch((err) => {
        if (!stale) console.error(err);
      });

    return () => {
      stale = true;
    };
  }, [requestURL, relativeURL, refetchTrigger, shouldFetch]);

  return { ...dataState, refetch };
};
