/**
 * Short names for the generated schemas. Duplicate class names in the API come out prefixed with
 * their module, so use these. Append only; never edit `schema.d.ts` by hand.
 */
import type { components } from "@/lib/api/schema";

type Schemas = components["schemas"];

export type User = Schemas["UserOut"];
export type Vocabulary = Schemas["VocabularyOut"];

export type Project = Schemas["ProjectOut"];
export type ProjectDetail = Schemas["ProjectDetail"];
export type ProjectFile = Schemas["ProjectFileOut"];
export type ProjectAnalysis = Schemas["ProjectAnalysisOut"];
export type ContentProfile = Schemas["ContentProfileOut"];
export type AiSelection = Schemas["AiSelectionOut"];

export type Document = Schemas["DocumentOut"];
export type DocumentDetail = Schemas["DocumentDetail"];
export type IngestResult = Schemas["IngestOut"];

export type Job = Schemas["JobOut"];
export type JobStatus = Schemas["JobOut"]["status"];
export type JobAccepted = Schemas["JobAccepted"];

export type Chunk = Schemas["ChunkOut"];
export type ChunkDetail = Schemas["ChunkDetail"];
export type ChunkConfig = Schemas["ChunkConfig"];
export type ChunkStatus = Schemas["ChunkStatusOut"];

export type FileAnalysis = Schemas["FileAnalysis"];
export type CorpusFile = Schemas["CorpusFile"];
export type CorpusAnalysis = Schemas["CorpusAnalysis"];
export type Recommendation = Schemas["RecommendationOut"];
/** What the recommend routes answer: the recommendation and its picks as a pipeline uses them. */
export type RecommendationAnswer = Schemas["RecommendationAnswerOut"];
export type RecommendationBrief = Schemas["RecommendationBrief"];
export type RecommendationFailed = Schemas["RecommendationFailed"];
export type RecommendedConfig = Schemas["RecommendedConfig"];
export type PipelineChoices = Schemas["PipelineChoices"];
export type RecommendStage = Schemas["retrivex__schemas__recommend__StageOut"];

export type QueryRequest = Schemas["retrivex__schemas__query__QueryRequest"];
export type QueryOut = Schemas["retrivex__schemas__query__QueryOut"];
export type QueryStage = Schemas["retrivex__schemas__query__StageOut"];
export type EnrichedQuery = Schemas["EnrichedQueryOut"];

export type Pipeline = Schemas["PipelineOut"];
export type PipelineSummary = Schemas["PipelineSummaryOut"];
export type PipelineConfig = Schemas["PipelineConfig"];

export type Dataset = Schemas["DatasetOut"];
export type DatasetDetail = Schemas["DatasetDetail"];
export type Evaluation = Schemas["EvaluationOut"];
export type EvaluationResult = Schemas["EvaluationResultOut"];
export type Benchmark = Schemas["BenchmarkOut"];
export type BenchmarkSummary = Schemas["BenchmarkSummaryOut"];
export type BenchSummary = Schemas["BenchSummaryOut"];

export type Strategy = Schemas["StrategyOut"];
export type Rerank = Schemas["RerankOut"];
export type QueryCost = Schemas["retrivex__schemas__cost__QueryOut"];
export type CostComparison = Schemas["retrivex__schemas__cost__CompareOut"];
export type EmbeddingComparison =
  Schemas["retrivex__schemas__embeddings__CompareOut"];

export type BenchReport = Schemas["BenchReportOut"];
export type BenchSweep = Schemas["BenchSweepOut"];
export type BenchCell = Schemas["BenchConfigSummary"];
export type BenchCalibration = Schemas["BenchCalibrationOut"];
export type BenchChoice = Schemas["BenchChoiceOut"];
export type BenchGroupRow = Schemas["BenchGroupRow"];
export type BenchGroupResult = Schemas["BenchGroupResult"];
export type BenchContextual = Schemas["BenchContextualOut"];
export type BenchParity = Schemas["BenchParityOut"];
export type BenchHoldoutComparison = Schemas["BenchHoldoutComparisonOut"];
export type SweepSpec = Schemas["SweepSpec"];
export type GoldenItem = Schemas["GoldenItem"];

export type ProjectPage = Schemas["Page_ProjectOut_"];
export type ProjectStats = Schemas["ProjectStatsOut"];
export type ProjectTemplate = Schemas["ProjectTemplateOut"];
export type TemplateId = ProjectTemplate["id"];
export type IngestIssue = Schemas["IngestIssue"];
export type QueryResult = Schemas["QueryResultOut"];
export type QueryTrace = Schemas["TraceOut"];
export type Augmentation = NonNullable<QueryRequest["augmentation"]>;
export type RerankMethod = Schemas["RerankMethodOut"];
export type AnalysisHistoryEntry = Schemas["AnalysisHistoryEntryOut"];
export type SelectedTechnique = Schemas["SelectedTechniqueOut"];
export type RecommendChoice = Schemas["ChoiceOut"];
export type PipelineRules = Schemas["RulesOut"];
export type Technique = Schemas["TechniqueOut"];

export type PipelineTest = Schemas["PipelineTestOut"];
export type SampleQueries = Schemas["SampleQueriesOut"];
