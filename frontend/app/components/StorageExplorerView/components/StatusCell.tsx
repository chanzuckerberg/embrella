import { Tag } from '@czi-sds/components';
import styled from '@emotion/styled';

import { gray100 } from '@app/common/theme';

import { statusLabel } from '../constants/statusLabels';
import { useStorageDecisions } from '../context/StorageDecisionContext';
import { StorageStatus } from '../types';

const QuietTag = styled(Tag)`
  background-color: ${gray100};
`;

const STATUS_COLOR: Record<StorageStatus, 'info' | 'negative' | 'neutral' | 'notice' | 'positive'> = {
  unset: 'neutral',
  preserve: 'positive',
  delete: 'negative',
  review: 'notice',
  mixed: 'info',
};

interface StatusCellProps {
  status: StorageStatus;
  /** Names the thing being decided, e.g. "session 26mar02a". */
  label: string;
  /**
   * Directories this row's decision covers. One entry for a run or a software
   * folder; one per software folder for a session.
   */
  pathPrefixes: string[];
  totalSizeDisplay: string;
  directoryCount: number;
  /** The row's own directory, where it has exactly one. Enables inherited detection. */
  pathPrefix?: string;
  decidedAtPrefix?: string | null;
  /** Runs the filters hide that this decision leaves out. */
  hiddenRunCount?: number;
}

/**
 * A row's preservation status, at any tier, and the control that sets it.
 */
export const StatusCell = ({
  status,
  label,
  pathPrefixes,
  totalSizeDisplay,
  directoryCount,
  pathPrefix,
  decidedAtPrefix,
  hiddenRunCount,
}: StatusCellProps): React.JSX.Element => {
  const context = useStorageDecisions();
  // Read-only without somewhere to write, e.g. only a session root is shown under a filter
  const decisions = pathPrefixes.length > 0 ? context : null;
  const inheritedFrom = decidedAtPrefix && pathPrefix && decidedAtPrefix !== pathPrefix ? decidedAtPrefix : null;
  const Component = status === 'unset' ? QuietTag : Tag;

  return (
    <Component
      label={statusLabel(status)}
      color={STATUS_COLOR[status] ?? 'neutral'}
      sdsType="secondary"
      sdsStyle="rounded"
      hover={Boolean(decisions)}
      onClick={
        decisions
          ? (event: React.MouseEvent<HTMLElement>) => {
              // Rows toggle expansion on click; without this the menu opens and
              // the row collapses underneath it.
              event.stopPropagation();
              decisions.openMenu(event.currentTarget, {
                label,
                pathPrefixes,
                status,
                totalSizeDisplay,
                directoryCount,
                inheritedFrom,
                hiddenRunCount,
              });
            }
          : undefined
      }
    />
  );
};
