import { Type } from "@sinclair/typebox";
import { ApiErrorEnvelopeSchema, BigIntString, DateTimeString, Nullable, PaginatedEnvelope, PaginationQuerySchema, UuidString } from "./common.js";
import { DeleteFeedingQuerySchema, DeleteRecordResponseSchema } from "./records.js";
import type { RouteDefinition } from "./routes.js";

const fields = {
  medicineName: Type.String({ minLength: 1, maxLength: 120 }),
  doseAmount: Type.Number({ minimum: 0, description: "Positive amount actually administered" }),
  doseUnit: Type.String({ minLength: 1, maxLength: 20 }),
  administeredAt: DateTimeString,
};
const notes = Nullable(Type.String({ maxLength: 1000 }));
const safetyInput = {
  acknowledgeActualAdministration: Type.Optional(Type.Boolean({ description: "Confirms this administration actually happened despite a safety warning" })),
  weightKg: Type.Optional(Type.Number({ minimum: 0, description: "Caregiver-verified weight for this check only" })),
};
const safetyResult = Type.Object({
  warnings: Type.Array(Type.String()),
  limitations: Type.Array(Type.String()),
}, { additionalProperties: false });
const record = Type.Object({
  id: UuidString, babyId: UuidString, familyId: UuidString, ...fields, notes,
  recordedByUserId: Nullable(UuidString), source: Type.String(), sourceAgent: Nullable(Type.String()),
  version: BigIntString, createdAt: DateTimeString, updatedAt: DateTimeString,
  safety: Type.Optional(safetyResult),
}, { additionalProperties: false });
const create = Type.Object({
  ...fields, notes: Type.Optional(notes), ...safetyInput,
  source: Type.Optional(Type.String()), sourceAgent: Type.Optional(Nullable(Type.String())),
}, { additionalProperties: false });
const update = Type.Object({
  ...Type.Partial(Type.Object(fields)).properties,
  notes: Type.Optional(notes), baseVersion: BigIntString, ...safetyInput,
}, { additionalProperties: false });
const query = Type.Object({
  ...PaginationQuerySchema.properties, from: Type.Optional(DateTimeString), to: Type.Optional(DateTimeString),
}, { additionalProperties: false });
const path = "/api/v1/babies/:babyId/medication-records";
const list = { path, params: Type.Object({ babyId: UuidString }) };
const item = { path: path + "/:id", params: Type.Object({ babyId: UuidString, id: UuidString }) };
const shared: Pick<RouteDefinition, "tags" | "implementationStatus"> = { tags: ["Records"], implementationStatus: "READY" };
const error = Type.Ref(ApiErrorEnvelopeSchema);
const errors = { 400: error, 401: error, 403: error, 404: error, 409: error };
const dto = Type.Object({ data: record });

export const MEDICATION_ROUTES: RouteDefinition[] = [
  { ...shared, ...list, method: "GET", operationId: "listMedicationRecords", summary: "List administered medications", querystring: query, responses: { 200: PaginatedEnvelope(record, { $id: "MedicationListResponse" }), ...errors } },
  { ...shared, ...list, method: "POST", operationId: "createMedicationRecord", summary: "Record medication administration", body: create, responses: { 201: dto, ...errors } },
  { ...shared, ...item, method: "GET", operationId: "getMedicationRecord", summary: "Get an administration", responses: { 200: dto, ...errors } },
  { ...shared, ...item, method: "PATCH", operationId: "updateMedicationRecord", summary: "Correct an administration", body: update, responses: { 200: dto, ...errors } },
  { ...shared, ...item, method: "DELETE", operationId: "deleteMedicationRecord", summary: "Delete an administration", querystring: DeleteFeedingQuerySchema, responses: { 200: DeleteRecordResponseSchema, ...errors } },
];
