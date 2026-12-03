'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Button, Icon } from '@czi-sds/components';
import { Alert, Box, IconButton, Stack, MenuItem, TextField, Tooltip, Typography } from '@mui/material';

import { updateDataset } from '../../services/depositionApi';
import { depositionKeys } from '../../queryKeys';
import {
  type AuthorRef,
  type CrossRef,
  type Dataset,
  type DatasetFunding,
  type DatasetSample,
  type SampleMetadataRequirements,
} from '../../types';
import { type AutoSaveState, useDraftAutoSave } from '../../hooks/useDraftAutoSave';
import { useDeposition } from '../../hooks/useDeposition';
import { CrossReferencesEditor } from '../../depositions/CrossReferencesEditor';
import { READ_ONLY_FIELDS_SX } from '../../components/readOnlyStyles';
import { Authors } from './sections/Authors';
import { BasicDetails } from './sections/BasicDetails';
import { BiologicalClassification } from './sections/BiologicalClassification';
import { isRequiredBioFieldMet } from './sections/bioRequirements';
import { Funding } from './sections/Funding';
import { Organism } from './sections/Organism';
import { mergePreparation } from './preparation';
import { Sample } from './sections/Sample';
import { SectionCard } from './sections/SectionCard';
import { type NavItem, SideNav } from './sections/SideNav';

function getScrollParent(el: HTMLElement | null): HTMLElement | null {
  let node = el?.parentElement ?? null;
  while (node) {
    const oy = getComputedStyle(node).overflowY;
    if (oy === 'auto' || oy === 'scroll') return node;
    node = node.parentElement;
  }
  return null;
}

const splitCsv = (s?: string): string[] =>
  (s ?? '')
    .split(',')
    .map((v) => v.trim())
    .filter(Boolean);

interface FormState {
  title: string;
  description: string;
  sample_preparation: string;
  grid_preparation: string;
  other_setup: string;
  assay_label: string;
  assay_ontology_id: string;
  is_authors_same_as_deposition: boolean;
  authors: AuthorRef[];
  funding: DatasetFunding[];
  crossRefs: CrossRef[];
  sample: DatasetSample;
}

function toForm(d: Dataset): FormState {
  const s = d.sample ?? {};
  return {
    title: d.title ?? '',
    description: d.description ?? '',
    sample_preparation: d.sample_preparation ?? '',
    grid_preparation: d.grid_preparation ?? '',
    other_setup: d.other_setup ?? '',
    assay_label: d.assay_label ?? '',
    assay_ontology_id: d.assay_ontology_id ?? '',
    is_authors_same_as_deposition: d.is_authors_same_as_deposition ?? true,
    authors: d.authors_json ?? [],
    funding: d.funding ?? [],
    crossRefs: [
      ...splitCsv(d.dataset_publications).map((value): CrossRef => ({ type: 'publication', value })),
      ...splitCsv(d.related_database_entries).map((value): CrossRef => ({ type: 'related_db', value })),
    ],
    sample: {
      sample_type: s.sample_type ?? '',
      organism_name: s.organism_name ?? '',
      organism_taxid: s.organism_taxid ?? null,
      tissue_name: s.tissue_name ?? '',
      tissue_id: s.tissue_id ?? '',
      cell_name: s.cell_name ?? '',
      cell_type_id: s.cell_type_id ?? '',
      cell_strain_name: s.cell_strain_name ?? '',
      cell_strain_id: s.cell_strain_id ?? '',
      cell_component_name: s.cell_component_name ?? '',
      cell_component_id: s.cell_component_id ?? '',
      development_stage_name: s.development_stage_name ?? '',
      development_stage_ontology_id: s.development_stage_ontology_id ?? '',
      disease_name: s.disease_name ?? '',
      disease_ontology_id: s.disease_ontology_id ?? '',
    },
  };
}

const NAV: NavItem[] = [
  { key: 'basic', label: 'Basic details', required: true },
  { key: 'sample', label: 'Sample', required: true },
  { key: 'organism', label: 'Organism', required: true },
  { key: 'bioclass', label: 'Biological classification', required: false },
  { key: 'authors', label: 'Authors', required: true },
  { key: 'funding', label: 'Funding & references', required: false },
];

const NO_SAMPLE_REQUIREMENTS: SampleMetadataRequirements = { organism_required: false, required_bio_field: null };

export function DatasetForm({
  dataset,
  reportSave,
  reportBlocking,
  readOnly,
}: {
  dataset: Dataset;
  reportSave?: (state: AutoSaveState) => void;
  reportBlocking?: (count: number) => void;
  readOnly: boolean;
}) {
  const queryClient = useQueryClient();
  const {
    data: deposition,
    isError: authorsError,
    isFetching: authorsFetching,
    refetch: retryAuthors,
  } = useDeposition(dataset.deposition);
  const depositionAuthors = deposition ? (deposition.authors_json ?? []) : undefined;
  const depositionAuthorCount = depositionAuthors?.length;
  const [form, setForm] = useState<FormState>(() => toForm(dataset));
  const refs = useRef<Record<string, HTMLDivElement | null>>({});
  const [active, setActive] = useState('basic');
  const [reusedFrom, setReusedFrom] = useState('');

  useEffect(() => {
    const scroller = getScrollParent(refs.current.basic);
    const onScroll = () => {
      const line = scroller ? scroller.getBoundingClientRect().top + 24 : 140;
      let current = NAV[0].key;
      for (const n of NAV) {
        const el = refs.current[n.key];
        if (el && el.getBoundingClientRect().top <= line) current = n.key;
      }
      setActive(current);
    };
    onScroll();
    const target: HTMLElement | Window = scroller ?? window;
    target.addEventListener('scroll', onScroll, { passive: true });
    return () => target.removeEventListener('scroll', onScroll);
  }, []);

  const save = useCallback(
    async (payload: FormState) => {
      const { crossRefs, authors, ...rest } = payload;
      const csv = (t: CrossRef['type']) =>
        crossRefs
          .filter((r) => r.type === t)
          .map((r) => r.value.trim())
          .filter(Boolean)
          .join(', ');
      const updated = await updateDataset(dataset.id, {
        ...rest,
        authors_json: authors,
        dataset_publications: csv('publication'),
        related_database_entries: csv('related_db'),
      });
      queryClient.setQueryData(depositionKeys.dataset(dataset.id), updated);
      queryClient.invalidateQueries({ queryKey: [...depositionKeys.all, 'submissions'] });
    },
    [dataset.id, queryClient]
  );

  const { status, isDirty, lastSavedAt, error, saveNow, discardChanges } = useDraftAutoSave(form, save, {
    enabled: !readOnly,
  });
  useEffect(() => {
    reportSave?.({ status, isDirty, lastSavedAt, error, saveNow, discardChanges });
  }, [status, isDirty, lastSavedAt, error, saveNow, discardChanges, reportSave]);

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) =>
    setForm((prev) => ({ ...prev, [key]: value }));
  const setSample = <K extends keyof DatasetSample>(key: K, value: DatasetSample[K]) =>
    setForm((prev) => ({ ...prev, sample: { ...prev.sample, [key]: value } }));

  const setFunding = (i: number, patch: Partial<DatasetFunding>) =>
    set(
      'funding',
      form.funding.map((f, idx) => (idx === i ? { ...f, ...patch } : f))
    );
  const addFunding = () => set('funding', [...form.funding, { funding_agency_name: '', grant_id: '' }]);
  const removeFunding = (i: number) =>
    set(
      'funding',
      form.funding.filter((_, idx) => idx !== i)
    );

  const addCrossRef = () => set('crossRefs', [...form.crossRefs, { type: 'publication', value: '' }]);

  const rules = dataset.sample_type_requirements;
  const requirements = rules?.[form.sample.sample_type ?? ''] ?? NO_SAMPLE_REQUIREMENTS;
  const { organism_required: organismRequired, required_bio_field: requiredBioField } = requirements;
  const authors = form.is_authors_same_as_deposition ? depositionAuthors : form.authors;
  const authorCount = authors?.length;
  const awaitingAuthors = form.is_authors_same_as_deposition && depositionAuthorCount === undefined;
  const issues = dataset.metadata_issues;
  const validationPending = isDirty || status === 'saving';
  useEffect(() => {
    reportBlocking?.(readOnly ? 0 : issues.length + Number(awaitingAuthors || validationPending));
  }, [issues.length, awaitingAuthors, validationPending, readOnly, reportBlocking]);
  const bioMet = isRequiredBioFieldMet(form.sample, requiredBioField);
  const organismMet = !!form.sample.organism_name?.trim() && form.sample.organism_taxid != null;

  // Any biological-classification field the user actually filled (optional counts only if filled).
  const bioHasContent = [
    form.sample.tissue_name,
    form.sample.cell_name,
    form.sample.cell_strain_name,
    form.sample.cell_component_name,
    form.sample.development_stage_name,
    form.sample.disease_name,
    form.assay_label,
    form.assay_ontology_id,
  ].some((v) => !!v?.trim());

  const nav = NAV.map((n) => {
    if (n.key === 'organism') return { ...n, required: organismRequired };
    if (n.key === 'bioclass') return { ...n, required: requiredBioField != null };
    return n;
  });

  const done: Record<string, boolean> = {
    basic: !!form.title.trim() && !!form.description.trim(),
    sample: !!form.sample.sample_type,
    organism: organismMet,
    bioclass: requiredBioField ? bioMet : bioHasContent,
    authors: (authorCount ?? 0) > 0,
    funding:
      form.funding.some((f) => !!f.funding_agency_name?.trim() || !!f.grant_id?.trim()) ||
      form.crossRefs.some((c) => !!c.value?.trim()),
  };
  const subLabel = (key: string): string => {
    if (key === 'bioclass') {
      if (!requiredBioField) return bioHasContent ? 'Complete' : 'Optional';
      return bioMet ? 'Complete' : 'Required';
    }
    if (key === 'organism' && !organismRequired) return organismMet ? 'Complete' : 'Optional';
    if (key === 'authors') return form.is_authors_same_as_deposition ? 'Deposition authors' : 'Custom';
    if (key === 'funding') return `${form.funding.length} ${form.funding.length === 1 ? 'entry' : 'entries'}`;
    return done[key] ? 'Complete' : 'Incomplete';
  };

  const jump = (key: string) => refs.current[key]?.scrollIntoView({ behavior: 'smooth', block: 'start' });

  return (
    <Box sx={{ ...READ_ONLY_FIELDS_SX, display: 'flex', alignItems: 'flex-start' }}>
      <SideNav nav={nav} active={active} done={done} subLabel={subLabel} onJump={jump} />

      <Box
        sx={{
          flex: 1,
          minWidth: 0,
          bgcolor: 'grey.50',
          borderRadius: 2,
          p: { xs: 2, md: 3 },
          borderLeft: '1px solid',
          borderColor: 'divider',
        }}
      >
        <Stack spacing={3}>
          {!readOnly && awaitingAuthors && (
            <Alert
              severity={authorsError && !authorsFetching ? 'error' : 'info'}
              action={
                authorsError && !authorsFetching ? (
                  <Button sdsType="primary" sdsStyle="minimal" size="small" onClick={() => void retryAuthors()}>
                    Retry
                  </Button>
                ) : undefined
              }
            >
              {authorsError && !authorsFetching
                ? 'Could not load deposition authors. Try again or choose Customize authors.'
                : 'Loading deposition authors…'}
            </Alert>
          )}
          {!readOnly && reportBlocking && validationPending && (
            <Alert severity="info">Checking required fields after saving...</Alert>
          )}
          {!readOnly && reportBlocking && !validationPending && issues.length > 0 && (
            <Alert severity="info">
              Complete the metadata before preparation:
              <Box component="ul" sx={{ m: 0, pl: 2.5 }}>
                {issues.map((message, index) => (
                  <li key={index}>{message}</li>
                ))}
              </Box>
            </Alert>
          )}
          <BasicDetails
            title={form.title}
            description={form.description}
            onChangeTitle={(v) => set('title', v)}
            onChangeDescription={(v) => set('description', v)}
            readOnly={readOnly}
            innerRef={(el) => {
              refs.current.basic = el;
            }}
          />

          {!readOnly && !!dataset.preparation_sources?.length && (
            <SectionCard
              title="Reuse recorded preparation"
              sectionKey="preparation-source"
              innerRef={() => {}}
              info={
                <Tooltip
                  title="Pick a grid and sample from your selected sessions to copy its recorded prep."
                  arrow
                  placement="top"
                >
                  <IconButton size="small" aria-label="Reuse preparation help">
                    <Icon sdsIcon="InfoCircle" sdsSize="s" color="purple" />
                  </IconButton>
                </Tooltip>
              }
              action={
                reusedFrom ? (
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
                    <Icon sdsIcon="CheckCircle" sdsSize="s" color="green" />
                    <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                      Copied - review below
                    </Typography>
                  </Box>
                ) : undefined
              }
            >
              <TextField
                select
                label="Copy from grid / sample"
                helperText="Pick a grid and sample from your selected sessions to copy its recorded prep."
                value={reusedFrom}
                size="small"
                fullWidth
                onChange={(event) => setReusedFrom(event.target.value)}
              >
                {dataset.preparation_sources.map((source) => (
                  <MenuItem
                    key={source.key}
                    value={source.key}
                    onClick={() => {
                      setForm((previous) => mergePreparation(previous, source));
                      setReusedFrom(source.key);
                    }}
                  >
                    {source.label}
                  </MenuItem>
                ))}
              </TextField>
            </SectionCard>
          )}

          <Sample
            sampleType={form.sample.sample_type ?? ''}
            requirements={rules ? requirements : undefined}
            samplePreparation={form.sample_preparation}
            gridPreparation={form.grid_preparation}
            otherSetup={form.other_setup}
            onChangeSampleType={(v) => setSample('sample_type', v)}
            onChangeSamplePreparation={(v) => set('sample_preparation', v)}
            onChangeGridPreparation={(v) => set('grid_preparation', v)}
            onChangeOtherSetup={(v) => set('other_setup', v)}
            readOnly={readOnly}
            innerRef={(el) => {
              refs.current.sample = el;
            }}
          />

          <Organism
            organismName={form.sample.organism_name ?? ''}
            organismTaxid={form.sample.organism_taxid ?? null}
            onChangeOrganismName={(v) => setSample('organism_name', v)}
            onChangeOrganismTaxid={(v) => setSample('organism_taxid', v)}
            taxidRequired={organismRequired}
            readOnly={readOnly}
            innerRef={(el) => {
              refs.current.organism = el;
            }}
          />

          <BiologicalClassification
            ontologyPatterns={dataset.ontology_patterns?.fields}
            sample={form.sample}
            requiredBioField={requiredBioField}
            assayLabel={form.assay_label}
            assayOntologyId={form.assay_ontology_id}
            onChangeSample={setSample}
            onChangeAssayLabel={(v) => set('assay_label', v)}
            onChangeAssayOntologyId={(v) => set('assay_ontology_id', v)}
            readOnly={readOnly}
            innerRef={(el) => {
              refs.current.bioclass = el;
            }}
          />

          <Authors
            sameAsDeposition={form.is_authors_same_as_deposition}
            onChangeSameAsDeposition={(v) => set('is_authors_same_as_deposition', v)}
            depositionAuthorCount={depositionAuthorCount}
            authors={form.authors}
            onChangeAuthors={(a) => set('authors', a)}
            readOnly={readOnly}
            innerRef={(el) => {
              refs.current.authors = el;
            }}
          />

          <Box
            ref={(el: HTMLDivElement | null) => {
              refs.current.funding = el;
            }}
            data-key="funding"
            sx={{ scrollMarginTop: 16 }}
          >
            <Stack spacing={3}>
              <Funding
                funding={form.funding}
                onAdd={addFunding}
                onChange={setFunding}
                onRemove={removeFunding}
                readOnly={readOnly}
                innerRef={() => {}}
              />
              <SectionCard
                title="Cross references"
                sectionKey="crossrefs"
                innerRef={() => {}}
                action={
                  !readOnly ? (
                    <Button
                      sdsType="primary"
                      sdsStyle="minimal"
                      size="small"
                      startIcon={<Icon sdsIcon="Plus" sdsSize="s" />}
                      onClick={addCrossRef}
                    >
                      Add entry
                    </Button>
                  ) : undefined
                }
              >
                <CrossReferencesEditor
                  entries={form.crossRefs}
                  onChange={(entries) => set('crossRefs', entries)}
                  disabled={readOnly}
                />
              </SectionCard>
            </Stack>
          </Box>
        </Stack>
      </Box>
    </Box>
  );
}
