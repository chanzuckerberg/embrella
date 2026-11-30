'use client';

import { useContext, useEffect, useState } from 'react';
import { Button, Icon } from '@czi-sds/components';
import {
  Box,
  Checkbox,
  Container,
  FormControl,
  FormControlLabel,
  IconButton,
  InputAdornment,
  MenuItem,
  Select,
  Tab,
  Tabs,
  TextField,
  Typography,
} from '@mui/material';

import { EntityTable } from '@app/common/components/EntityTable/EntityTable';
import {
  TableDispatchContext,
  TableStateActionTypes,
  TableStateContext,
} from '@app/common/components/TableStateProvider/TableStateProvider';
import { API } from '@app/common/constants/api';

import { useDebounced } from '../hooks/useDebounced';
import { useSubmissionCounts } from '../hooks/useSubmissions';
import type { Dataset, Deposition, DepositionFilterCategory } from '../types';
import { FILTERS, SORT_OPTIONS, type FilterKey, type SortKey } from './constants';
import { SUBMISSION_COLUMN_DEFS } from './columns';
import { DatasetRow } from './components/DatasetRow';
import { GroupHeaderRow } from './components/GroupHeaderRow';
import { ReservationModal } from './components/ReservationModal';

const EMPTY_COUNTS = { all: 0, by_status: { draft: 0, syncing: 0, pushed: 0, failed: 0 }, deposition_count: 0 };

// The three dropdown options are really two sort keys with a direction.
const SORT_TO_STATE: Record<SortKey, { id: string; desc: boolean }> = {
  recent: { id: 'updated', desc: true },
  oldest: { id: 'updated', desc: false },
  dataset_id: { id: 'datasetId', desc: false },
};
function stateToSortKey(sort?: { id: string; desc: boolean }): SortKey {
  if (sort?.id === 'datasetId') return 'dataset_id';
  if (sort && !sort.desc) return 'oldest';
  return 'recent';
}

function firstValue(value: unknown): string | undefined {
  return Array.isArray(value) ? (value[0] as string | undefined) : undefined;
}

export function SubmissionsBrowser() {
  const state = useContext(TableStateContext);
  const dispatch = useContext(TableDispatchContext);

  const status = firstValue(state.filterState.status);
  const activeFilter: FilterKey = (status as FilterKey) ?? 'all';
  const scope = (state.filterState.scope as string[] | undefined)?.includes('mine') ? 'mine' : undefined;
  const sortKey = stateToSortKey(state.sortState[0]);
  const stateSearch = firstValue(state.filterState.search) ?? '';

  const [newOpen, setNewOpen] = useState(false);
  const [addDatasetFor, setAddDatasetFor] = useState<Deposition | null>(null);
  const [search, setSearch] = useState(() => stateSearch);
  const [rowCount, setRowCount] = useState<number | null>(null);
  // We track collapsed groups ourselves so they stay collapsed when you change pages.
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set());
  const toggle = (id: number) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const counts = useSubmissionCounts(scope).data ?? EMPTY_COUNTS;

  const setFilter = (category: DepositionFilterCategory, value: string[]) =>
    dispatch({ type: TableStateActionTypes.UpdateFilter, payload: { categoryFilter: { category, value } } });
  const setSort = (key: SortKey) =>
    dispatch({
      type: TableStateActionTypes.UpdateSort,
      payload: { sortBy: state.sortState, updaterOrValue: [SORT_TO_STATE[key]] },
    });

  // Send the search to the table once typing pauses. Skip the first run so a bookmarked search isn't wiped.
  const debouncedSearch = useDebounced(search.trim(), 300);
  useEffect(() => {
    if (debouncedSearch !== stateSearch) setFilter('search', debouncedSearch ? [debouncedSearch] : []);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only re-run when the debounced term changes
  }, [debouncedSearch]);

  const tabCount = (key: FilterKey) => (key === 'all' ? counts.all : counts.by_status[key]);
  const hasFilters = activeFilter !== 'all' || !!debouncedSearch || scope === 'mine';

  return (
    <Container maxWidth="lg" sx={{ py: 4 }}>
      <Box sx={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', mb: 2 }}>
        <Box>
          <Typography variant="h4" sx={{ fontWeight: 700 }}>
            Submissions
          </Typography>
          <Typography color="text.secondary">
            {counts.all} {counts.all === 1 ? 'dataset' : 'datasets'} across {counts.deposition_count}{' '}
            {counts.deposition_count === 1 ? 'deposition' : 'depositions'}
          </Typography>
        </Box>
        <Button sdsType="primary" sdsStyle="solid" onClick={() => setNewOpen(true)}>
          + New Submission
        </Button>
      </Box>

      <Tabs
        value={activeFilter}
        onChange={(_, v: FilterKey) => setFilter('status', v === 'all' ? [] : [v])}
        sx={{ mb: 2, borderBottom: 1, borderColor: 'divider', minHeight: 40 }}
      >
        {FILTERS.map((f) => (
          <Tab
            key={f.key}
            value={f.key}
            label={
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
                {f.label}
                <Box
                  component="span"
                  sx={{
                    minWidth: 20,
                    px: 0.75,
                    borderRadius: 5,
                    fontSize: 12,
                    fontWeight: 600,
                    lineHeight: '18px',
                    textAlign: 'center',
                    bgcolor: activeFilter === f.key ? 'primary.main' : 'action.selected',
                    color: activeFilter === f.key ? 'primary.contrastText' : 'text.secondary',
                  }}
                >
                  {tabCount(f.key)}
                </Box>
              </Box>
            }
            sx={{ minHeight: 40, textTransform: 'none' }}
          />
        ))}
      </Tabs>

      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 2, mb: 2 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, flex: 1 }}>
          <FormControlLabel
            control={
              <Checkbox
                size="small"
                checked={scope === 'mine'}
                onChange={(e) => setFilter('scope', e.target.checked ? ['mine'] : [])}
              />
            }
            label="Only Mine"
            sx={{ whiteSpace: 'nowrap', mr: 0 }}
          />
          <TextField
            size="small"
            placeholder="Search datasets or depositions"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            sx={{ flex: 1, maxWidth: 400 }}
            InputProps={{
              startAdornment: (
                <InputAdornment position="start">
                  <Icon sdsIcon="Search" sdsSize="s" color="gray" />
                </InputAdornment>
              ),
              endAdornment: search ? (
                <InputAdornment position="end">
                  <IconButton size="small" aria-label="Clear search" onClick={() => setSearch('')}>
                    <Icon sdsIcon="XMark" sdsSize="xs" color="gray" />
                  </IconButton>
                </InputAdornment>
              ) : null,
            }}
          />
        </Box>
        <FormControl size="small" sx={{ minWidth: 220 }}>
          <Select
            value={sortKey}
            onChange={(e) => setSort(e.target.value as SortKey)}
            renderValue={(v) => `Sort: ${SORT_OPTIONS.find((o) => o.key === v)?.label ?? ''}`}
          >
            {SORT_OPTIONS.map((o) => (
              <MenuItem key={o.key} value={o.key}>
                {o.label}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
      </Box>

      {/* White header like the mockup; only here, other tables keep the grey one. */}
      <Box sx={{ '& thead th': { backgroundColor: 'transparent' } }}>
        <EntityTable<Deposition>
          entityApi={API.SUBMISSIONS}
          entityApiResponseField="deposition"
          columnDefs={SUBMISSION_COLUMN_DEFS}
          getSubRows={(row: Deposition) => row.datasets}
          onRowCountChange={setRowCount}
          renderGroupHeader={(row) => (
            <GroupHeaderRow
              deposition={row.original}
              open={!collapsed.has(row.original.id)}
              onToggle={() => toggle(row.original.id)}
              onAddDataset={() => setAddDatasetFor(row.original)}
            />
          )}
          renderInlineSubRow={(subRow, parentRow) => {
            const dep = parentRow.original;
            if (collapsed.has(dep.id)) return null;
            return <DatasetRow dataset={subRow.original as unknown as Dataset} isOwner={dep.is_owner} />;
          }}
        />
      </Box>

      {rowCount === 0 && (
        <Box sx={{ color: 'text.secondary', py: 6, textAlign: 'center' }}>
          {hasFilters ? (
            <Typography>No datasets match your search or filter.</Typography>
          ) : (
            <>
              <Typography>No submissions yet.</Typography>
              <Typography variant="body2">Use “+ New Submission” to reserve a deposition and get started.</Typography>
            </>
          )}
        </Box>
      )}

      {newOpen && <ReservationModal open onClose={() => setNewOpen(false)} />}
      {addDatasetFor && (
        <ReservationModal
          open
          onClose={() => setAddDatasetFor(null)}
          initialMode="existing_deposition"
          lockedDeposition={addDatasetFor}
        />
      )}
    </Container>
  );
}
