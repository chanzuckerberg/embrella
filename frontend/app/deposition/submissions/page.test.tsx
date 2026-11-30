import '@testing-library/jest-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';

import {
  getInitialTableState,
  TableDispatchContext,
  TableStateActionTypes,
  TableStateContext,
  type TableState,
} from '@app/common/components/TableStateProvider/TableStateProvider';
import { useFetchTableData } from '@app/common/hooks/useFetchTableData/useFetchTableData';

import { SubmissionsBrowser } from './SubmissionsBrowser';
import { useSubmissionCounts } from '../hooks/useSubmissions';

jest.mock('../hooks/useSubmissions', () => ({ useSubmissionCounts: jest.fn() }));
jest.mock('@app/common/hooks/useFetchTableData/useFetchTableData', () => ({ useFetchTableData: jest.fn() }));

const mockFetch = useFetchTableData as jest.Mock;
const mockCounts = useSubmissionCounts as jest.Mock;

const DATASETS = [
  { id: 1, dataset_id: 100, title: 'A', status: 'pushed', type: 'Dataset', session_names: [], session_count: 0 },
  { id: 2, dataset_id: 101, title: 'B', status: 'pushed', type: 'Dataset', session_names: ['s1'], session_count: 1 },
  {
    id: 3,
    dataset_id: 102,
    title: 'C',
    status: 'draft',
    type: 'Annotations only',
    session_names: ['s2'],
    session_count: 1,
  },
];
const DEP = { id: 1, deposition_id: 10001, title: 'Test dep', is_owner: true, datasets: DATASETS };

const tableData = (entities: unknown[] = [DEP]) => ({
  entities,
  pagination: { page: 1, pageSize: 10, totalPages: 1, totalResults: entities.length },
  sortBy: { sort: 'updated', asc: false },
  refetch: jest.fn(),
});

const counts = (over = {}) => ({
  data: { all: 3, by_status: { draft: 1, syncing: 0, pushed: 2, failed: 0 }, deposition_count: 1, ...over },
});

const dispatch = jest.fn();
function renderBrowser(state: TableState = getInitialTableState()) {
  return render(
    <TableDispatchContext.Provider value={dispatch}>
      <TableStateContext.Provider value={state}>
        <SubmissionsBrowser />
      </TableStateContext.Provider>
    </TableDispatchContext.Provider>
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockCounts.mockReturnValue(counts());
  mockFetch.mockReturnValue(tableData());
});

describe('SubmissionsBrowser', () => {
  it('renders the band, datasets, headline, and per-row + add-dataset actions', () => {
    renderBrowser();
    expect(screen.getByText(/Deposition cdp-10001/)).toBeInTheDocument();
    expect(screen.getByText('Annotations only')).toBeInTheDocument();
    expect(screen.getByText(/3 datasets across 1 deposition/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Add dataset' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Resume' })).toBeInTheDocument(); // owner draft
    expect(screen.getAllByRole('link', { name: 'View' }).length).toBeGreaterThan(0);
  });

  it('shows the empty state when the deposition has no rows and no filter is active', () => {
    mockFetch.mockReturnValue(tableData([]));
    renderBrowser();
    expect(screen.getByText('No submissions yet.')).toBeInTheDocument();
  });

  it('dispatches the status filter when a tab is clicked', () => {
    renderBrowser();
    fireEvent.click(screen.getByRole('tab', { name: /Upload complete/ }));
    expect(dispatch).toHaveBeenCalledWith({
      type: TableStateActionTypes.UpdateFilter,
      payload: { categoryFilter: { category: 'status', value: ['pushed'] } },
    });
  });

  it('dispatches the sort key + direction from the dropdown', () => {
    renderBrowser();
    fireEvent.mouseDown(screen.getByRole('combobox'));
    fireEvent.click(screen.getByRole('option', { name: 'Dataset ID' }));
    expect(dispatch).toHaveBeenCalledWith({
      type: TableStateActionTypes.UpdateSort,
      payload: { sortBy: [], updaterOrValue: [{ id: 'datasetId', desc: false }] },
    });
  });

  it('dispatches scope=mine when Only Mine is checked', () => {
    renderBrowser();
    fireEvent.click(screen.getByLabelText('Only Mine'));
    expect(dispatch).toHaveBeenCalledWith({
      type: TableStateActionTypes.UpdateFilter,
      payload: { categoryFilter: { category: 'scope', value: ['mine'] } },
    });
  });

  it('pushes the debounced search into table state', () => {
    jest.useFakeTimers();
    try {
      renderBrowser();
      fireEvent.change(screen.getByPlaceholderText('Search datasets or depositions'), { target: { value: '102' } });
      act(() => jest.advanceTimersByTime(300));
      expect(dispatch).toHaveBeenCalledWith({
        type: TableStateActionTypes.UpdateFilter,
        payload: { categoryFilter: { category: 'search', value: ['102'] } },
      });
    } finally {
      jest.useRealTimers();
    }
  });
});
