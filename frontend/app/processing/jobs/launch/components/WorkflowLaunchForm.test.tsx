import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import WorkflowLaunchForm from './WorkflowLaunchForm';
import type { ProcessorSchema, SectionContext } from '@app/common/types/workflow';

jest.mock('@app/common/services/workflowApi', () => ({
  executeWorkflow: jest.fn(),
  fetchProcessorDefaults: jest.fn().mockResolvedValue({ defaults: {} }),
  fetchProcessorMetadata: jest.fn().mockResolvedValue({}),
  fetchProcessorOptions: jest.fn().mockResolvedValue({ options: {} }),
  previewWorkflowScript: jest.fn(),
  validateProcessorParams: jest.fn(),
}));
jest.mock('@app/common/queries/fetchResource', () => ({
  fetchResource: jest.fn().mockResolvedValue({ username: 'tester' }),
  postResource: jest.fn(),
}));
jest.mock('@app/common/components/SSHSetupModal', () => ({ SSHSetupModal: () => null }));

const FIELD = 'tilt_offset_value';

const PROCESSOR = {
  name: 'aretomo3',
  display_name: 'AreTomo3',
  version: '1',
  default_cluster: 'c',
  allowed_clusters: [],
};

const SCHEMA: ProcessorSchema = {
  success: true,
  processor: 'aretomo3',
  display_name: 'AreTomo3',
  version: '1',
  default_cluster: 'c',
  allowed_clusters: [],
  schema: {
    type: 'object',
    properties: {
      [FIELD]: { type: 'number', title: 'Tilt Offset (°)', 'x-parameter-group': 'alignment' },
    },
  },
};

describe('WorkflowLaunchForm revealField', () => {
  beforeAll(() => {
    // jsdom has no layout
    Element.prototype.scrollIntoView = jest.fn();
  });

  it('opens the field group and focuses the field', async () => {
    render(
      <WorkflowLaunchForm
        processor={PROCESSOR}
        schema={SCHEMA}
        cluster="c"
        sessionSelectionConfig={{ requiresSessionSelection: false }}
        additionalSections={({ revealField }: SectionContext) => (
          <button type="button" onClick={() => revealField(FIELD)}>
            reveal
          </button>
        )}
      />
    );

    const summary = screen.getByRole('button', { name: 'Alignment' });
    expect(summary).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(screen.getByRole('button', { name: 'reveal' }));

    expect(summary).toHaveAttribute('aria-expanded', 'true');
    await waitFor(() => expect(document.getElementById(`param-${FIELD}`)).toHaveFocus());
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  });
});
