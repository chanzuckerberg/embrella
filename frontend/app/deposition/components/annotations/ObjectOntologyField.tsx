'use client';

import { type ReactNode, useEffect, useMemo, useState } from 'react';
import {
  Autocomplete,
  Box,
  CircularProgress,
  MenuItem,
  Stack,
  type SxProps,
  TextField,
  type Theme,
  Typography,
} from '@mui/material';

import { useDebounced } from '../../hooks/useDebounced';
import { useOntologySearch, useOntologyTerm } from '../../hooks/useOntology';
import { GO_CELLULAR_COMPONENT_IRI, type OntologyTerm } from '../../services/ols';
import type { DepositionAnnotation, OntologyPattern } from '../../types';
import { OntologyOption } from '../OntologyOption';

interface ObjectOntology {
  type: string;
  ontology: string;
  prefix: string;
  separator?: string; // only for detecting an existing id's prefix (EMD-, PDB-); ':' otherwise
  manualOnly?: boolean;
  childrenOf?: string;
}

const OBJECT_ONTOLOGIES: ObjectOntology[] = [
  {
    type: 'GO',
    ontology: 'go',
    prefix: 'GO',
    childrenOf: GO_CELLULAR_COMPONENT_IRI,
  },
  { type: 'UBERON', ontology: 'uberon', prefix: 'UBERON' },
  { type: 'CHEBI', ontology: 'chebi', prefix: 'CHEBI' },
  {
    type: 'UniProtKB',
    ontology: '',
    prefix: 'UniProtKB',
    manualOnly: true,
  },
  {
    type: 'CDPO',
    ontology: '',
    prefix: 'CDPO',
    manualOnly: true,
  },
  {
    type: 'EMDB',
    ontology: '',
    prefix: 'EMD',
    separator: '-',
    manualOnly: true,
  },
  {
    type: 'PDB',
    ontology: '',
    prefix: 'PDB',
    separator: '-',
    manualOnly: true,
  },
];

export function ObjectOntologyField({
  ontologyPatterns,
  name,
  id,
  onChange,
  disabled,
  showRequiredErrors = false,
  sx,
}: {
  ontologyPatterns?: Record<string, OntologyPattern>;
  name: string;
  id: string;
  onChange: (patch: Partial<DepositionAnnotation>) => void;
  disabled?: boolean;
  showRequiredErrors?: boolean;
  sx?: SxProps<Theme>;
}) {
  const inferred = OBJECT_ONTOLOGIES.find((o) => id.startsWith(`${o.prefix}${o.separator ?? ':'}`)) ?? null;
  const [picked, setPicked] = useState<ObjectOntology | null>(null);
  const cfg = picked ?? inferred;
  const lockOntology = () => {
    if (!picked && inferred) setPicked(inferred);
  };
  const [ontologyTouched, setOntologyTouched] = useState(false);
  const [query, setQuery] = useState(id);
  const debounced = useDebounced(query, 300);
  const searchable = !!cfg && !cfg.manualOnly;
  const { data: options = [], isFetching } = useOntologySearch(
    debounced,
    cfg?.ontology ?? '',
    searchable,
    cfg?.childrenOf
  );
  const {
    data: resolved,
    isFetching: validating,
    isError: lookupError,
  } = useOntologyTerm(id, cfg?.ontology ?? '', searchable);
  const rule = cfg ? ontologyPatterns?.[cfg.type] : undefined;
  const idPattern = rule ? new RegExp(rule.pattern) : undefined;
  const formatOk = idPattern?.test(id.trim());
  const idResolved = !!resolved && resolved.id.toLowerCase() === id.trim().toLowerCase();

  const selectedValue = useMemo<OntologyTerm | null>(() => {
    if (!id.trim()) return null;
    return idResolved && resolved ? resolved : { id, label: id, synonyms: [] };
  }, [id, idResolved, resolved]);

  useEffect(() => {
    if (disabled || !idResolved || !resolved) return;
    if (name.trim() !== '') return;
    onChange({ object_name: resolved.label });
  }, [disabled, idResolved, resolved, name, onChange]);

  const selectType = (type: string) => {
    setPicked(OBJECT_ONTOLOGIES.find((o) => o.type === type) ?? null);
    setQuery('');
    onChange({ object_id: '' });
  };

  const nameEmpty = !name.trim();
  let nameHelper = ' ';
  if (!disabled && nameEmpty) nameHelper = 'Name is required; pick an ID below.';
  else if (!disabled && !id.trim()) nameHelper = 'Edit if needed.';

  const idMissing = showRequiredErrors && !id.trim();
  let idField: ReactNode;
  if (disabled) {
    idField = (
      <TextField
        label="Object ID"
        value={id}
        size="small"
        fullWidth
        InputProps={{ readOnly: true }}
        helperText={resolved?.label}
      />
    );
  } else if (!cfg) {
    idField = (
      <TextField
        label="Object ID"
        required
        size="small"
        fullWidth
        disabled
        placeholder="Choose an ontology first"
        helperText={
          idMissing ? 'Object ID is required; choose an ontology first.' : 'Search unlocks after picking an ontology.'
        }
      />
    );
  } else if (searchable) {
    let idHelper = `Search ${cfg.type} by name, or paste an ID.`;
    let idError = idMissing;
    if (idMissing) idHelper = 'Object ID is required.';
    if (id.trim()) {
      if (formatOk === false) {
        idHelper = `Invalid ID format for ${cfg.type}.`;
        idError = true;
      } else if (validating) {
        idHelper = 'Checking…';
      } else if (idResolved) {
        idHelper = `${resolved?.label ?? id} · ${id}`;
      } else if (formatOk === undefined) {
        idHelper = 'ID format is checked when saving.';
      } else if (lookupError) {
        idHelper = 'Valid format · lookup unavailable';
      } else {
        idHelper = 'ID not found';
        idError = true;
      }
    }
    idField = (
      <Autocomplete<OntologyTerm, false, false, true>
        freeSolo
        options={options}
        loading={isFetching}
        filterOptions={(x) => x}
        getOptionLabel={(o) => (typeof o === 'string' ? o : `${o.label} (${o.id})`)}
        isOptionEqualToValue={(a, b) => a.id === b.id}
        value={selectedValue}
        inputValue={query || id}
        onInputChange={(_, v, reason) => {
          if (reason === 'reset') return;
          lockOntology();
          setQuery(v);
          const trimmed = v.trim();
          // Without the rules, don't promote typed text — a partial id would 400 the session save.
          // A pasted id still resolves via search; picking the suggestion sets object_id safely.
          const isId = idPattern?.test(trimmed) ?? false;
          onChange({ object_id: isId ? trimmed : '' });
        }}
        onChange={(_, val) => {
          if (val && typeof val !== 'string') {
            setQuery(val.id);
            onChange(name.trim() ? { object_id: val.id } : { object_id: val.id, object_name: val.label });
          }
        }}
        renderOption={(props, o: OntologyTerm) => (
          <Box component="li" {...props} key={o.id}>
            <OntologyOption term={o} />
          </Box>
        )}
        renderInput={(params) => (
          <TextField
            {...params}
            label="Object ID"
            required
            size="small"
            error={idError}
            placeholder={`Search ${cfg.type} by name, or paste ID`}
            helperText={idHelper}
            InputProps={{
              ...params.InputProps,
              endAdornment: (
                <>
                  {isFetching ? <CircularProgress size={16} /> : null}
                  {params.InputProps.endAdornment}
                </>
              ),
            }}
          />
        )}
      />
    );
  } else {
    let helper = `Enter the ${cfg.type} ID.`;
    if (id.trim() && formatOk === false) helper = `Expected format like ${rule?.example}`;
    else if (id.trim() && formatOk === undefined) helper = 'ID format is checked when saving.';
    if (idMissing) helper = 'Object ID is required.';
    idField = (
      <TextField
        label="Object ID"
        required
        size="small"
        fullWidth
        value={id}
        onChange={(e) => {
          lockOntology();
          onChange({ object_id: e.target.value.trim() });
        }}
        placeholder={rule?.example}
        error={idMissing || (!!id.trim() && formatOk === false)}
        helperText={helper}
      />
    );
  }

  return (
    <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} alignItems={{ md: 'flex-start' }} sx={sx}>
      <TextField
        select={!disabled}
        size="small"
        label="Ontology"
        required
        value={cfg?.type ?? ''}
        onChange={(e) => selectType(e.target.value)}
        InputProps={{ readOnly: disabled }}
        onBlur={() => setOntologyTouched(true)}
        error={!disabled && !cfg && ontologyTouched}
        helperText={!cfg && !disabled ? 'Required - choose the ontology this object belongs to.' : ' '}
        InputLabelProps={{ shrink: true }}
        SelectProps={{
          displayEmpty: true,
          renderValue: (v) =>
            (v as string) || (
              <Typography component="span" color="text.disabled">
                Select ontology
              </Typography>
            ),
        }}
        sx={{ width: 200, flexShrink: 0 }}
      >
        {OBJECT_ONTOLOGIES.map((o) => (
          <MenuItem key={o.type} value={o.type}>
            {o.type}
          </MenuItem>
        ))}
      </TextField>

      <TextField
        label="Object name"
        required
        size="small"
        sx={{ flex: 1, minWidth: 0 }}
        value={name}
        onChange={(e) => {
          if (e.target.value.trim() === '') {
            lockOntology();
            setQuery('');
            onChange({ object_name: '', object_id: '' });
          } else {
            onChange({ object_name: e.target.value });
          }
        }}
        InputProps={{ readOnly: disabled }}
        error={!disabled && nameEmpty}
        helperText={nameHelper}
      />

      <Box sx={{ flex: 1, minWidth: 0 }}>{idField}</Box>
    </Stack>
  );
}
