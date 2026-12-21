-- CreateTable: medication_records
CREATE TABLE "medication_records" (
    "id" TEXT NOT NULL,
    "family_id" TEXT NOT NULL,
    "baby_id" TEXT NOT NULL,
    "medicine_name" TEXT NOT NULL,
    "administered_at" TIMESTAMPTZ(3) NOT NULL,
    "dose_amount" DOUBLE PRECISION NOT NULL CHECK ("dose_amount" > 0 AND "dose_amount" < 'Infinity'::float8),
    "dose_unit" TEXT NOT NULL CHECK (length(trim("dose_unit")) BETWEEN 1 AND 20),
    "notes" TEXT,
    "source" TEXT NOT NULL DEFAULT 'manual',
    "source_agent" TEXT,
    "recorded_by_user_id" TEXT,
    "version" INTEGER NOT NULL DEFAULT 1,
    "deleted_at" TIMESTAMPTZ(3),
    "created_at" TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "updated_at" TIMESTAMPTZ(3) NOT NULL,

    CONSTRAINT "medication_records_pkey" PRIMARY KEY ("id")
);

-- Foreign Keys
ALTER TABLE "medication_records"
    ADD CONSTRAINT "medication_records_family_id_fkey"
    FOREIGN KEY ("family_id") REFERENCES "families"("id") ON DELETE CASCADE ON UPDATE CASCADE;

ALTER TABLE "medication_records"
    ADD CONSTRAINT "medication_records_family_id_baby_id_fkey"
    FOREIGN KEY ("family_id", "baby_id") REFERENCES "babies"("family_id", "id") ON DELETE CASCADE ON UPDATE CASCADE;

-- Constraints
ALTER TABLE "medication_records"
    ADD CONSTRAINT "medication_records_medicine_name_check"
    CHECK (length(trim("medicine_name")) BETWEEN 1 AND 120);

ALTER TABLE "medication_records"
    ADD CONSTRAINT "medication_records_version_check"
    CHECK ("version" > 0);

-- Indexes
CREATE INDEX "ix_medication_records_baby_timeline" ON "medication_records"("baby_id", "deleted_at", "administered_at" DESC, "id" DESC);
CREATE INDEX "ix_medication_records_family_timeline" ON "medication_records"("family_id", "deleted_at", "administered_at" DESC);
