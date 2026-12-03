import { GO_CELLULAR_COMPONENT_IRI } from '../../../services/ols';
import type { DatasetSample } from '../../../types';

export interface BioRow {
  key: string;
  label: string;
  prefix: string;
  ontology: string;
  nameKey: keyof DatasetSample;
  idKey: keyof DatasetSample;
  lookup: string;
  manualOnly?: boolean;
  /** Restrict OLS suggestions */
  childrenOf?: string;
  description: string;
}

export const BIO_ROWS: BioRow[] = [
  {
    key: 'tissue',
    label: 'Tissue',
    prefix: 'UBERON',
    ontology: 'uberon,cl,bto,fbbt,wbbt,zfa',
    nameKey: 'tissue_name',
    idKey: 'tissue_id',
    lookup: 'https://www.ebi.ac.uk/ols4/ontologies/uberon',
    description: 'The tissue or anatomical structure the sample came from',
  },
  {
    key: 'cell_type',
    label: 'Cell type',
    prefix: 'CL',
    ontology: 'cl,uberon,fbbt,wbbt,zfa',
    nameKey: 'cell_name',
    idKey: 'cell_type_id',
    lookup: 'https://www.ebi.ac.uk/ols4/ontologies/cl',
    description: 'The kind of cell imaged (e.g. neuron, T cell)',
  },
  {
    // Not in OLS - manual id entry (format-validated) + Cellosaurus lookup.
    key: 'cell_strain',
    label: 'Cell strain',
    prefix: 'CVCL',
    ontology: '',
    manualOnly: true,
    nameKey: 'cell_strain_name',
    idKey: 'cell_strain_id',
    lookup: 'https://www.cellosaurus.org',
    description: 'A specific cell line or strain (e.g. HeLa)',
  },
  {
    key: 'cell_component',
    label: 'Cell component',
    prefix: 'GO',
    ontology: 'go',
    nameKey: 'cell_component_name',
    idKey: 'cell_component_id',
    lookup: 'https://www.ebi.ac.uk/ols4/ontologies/go',
    childrenOf: GO_CELLULAR_COMPONENT_IRI,
    description: 'The subcellular structure or organelle imaged',
  },
  {
    key: 'development_stage',
    label: 'Development stage',
    prefix: 'UBERON',
    ontology: 'uberon,hsapdv,mmusdv,zfs,fbdv',
    nameKey: 'development_stage_name',
    idKey: 'development_stage_ontology_id',
    lookup: 'https://www.ebi.ac.uk/ols4/ontologies/uberon',
    description: 'The developmental stage of the organism',
  },
  {
    key: 'disease',
    label: 'Disease',
    prefix: 'MONDO',
    ontology: 'mondo,pato',
    nameKey: 'disease_name',
    idKey: 'disease_ontology_id',
    lookup: 'https://www.ebi.ac.uk/ols4/ontologies/mondo',
    description: 'Any disease or condition associated with the sample',
  },
];
