import { act, renderHook } from '@testing-library/react';
import { delay } from '@testing/utils';
import { URL_FOO } from '@testing/constants';
import { useFetchData } from '@hooks/useFetchData/useFetchData';
import { fetchResource } from '@app/common/queries/fetchResource';

jest.mock('@app/common/queries/fetchResource', () => ({ fetchResource: jest.fn() }));
const mockFetchResource = fetchResource as jest.Mock;

// The hook lives under hooks/, which jest's testMatch excludes; this file sits in __tests__/ so it runs.
describe('useFetchData out-of-order responses', () => {
  it('ignores a superseded response so the newest request wins', async () => {
    const resolvers: Array<(res: Response) => void> = [];
    mockFetchResource.mockImplementation(() => new Promise<Response>((resolve) => resolvers.push(resolve)));
    const ok = (body: string) => ({ status: 200, json: async () => body }) as unknown as Response;

    const { rerender, result } = renderHook(({ q }) => useFetchData<string>(URL_FOO, { q }), {
      initialProps: { q: 'old' },
    });
    rerender({ q: 'new' }); // supersedes the first request
    expect(resolvers).toHaveLength(2); // one request per distinct URL

    await act(async () => {
      resolvers[1](ok('new')); // newest resolves first
      resolvers[0](ok('old')); // stale resolves second — must be ignored
      await delay();
    });
    expect(result.current.data).toBe('new');
  });
});
