import type { ColumnDef } from '@tanstack/react-table';
import { Box } from '@mui/material';

import type { AccessorReturnType } from '@app/common/components/EntityTable/types';

import type { Deposition } from '../types';
import { COLS } from './constants';

// The columns only give the header, widths and count. The rows are drawn by GroupHeaderRow and DatasetRow.
export const SUBMISSION_COLUMN_DEFS: ColumnDef<Deposition, AccessorReturnType>[] = COLS.map((c) => ({
  id: c.key,
  size: c.width,
  enableSorting: false,
  header: () => (
    <Box
      component="span"
      sx={{
        display: 'block',
        fontSize: 12,
        letterSpacing: 0.6,
        textTransform: 'uppercase',
        color: 'text.secondary',
        textAlign: c.align,
      }}
    >
      {c.label}
    </Box>
  ),
}));
