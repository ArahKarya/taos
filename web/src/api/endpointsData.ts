import { get, type Result } from "./client";
import type { DataCoverage } from "./typesData";

export const apiData = {
  coverage: (profile: string): Promise<Result<DataCoverage>> => get<DataCoverage>(`/profiles/${encodeURIComponent(profile)}/data/coverage`),
};
