package backend

import (
	"math"
	"strings"
	"testing"
	"time"
)

func TestMedicationSafetyBoundaries(t *testing.T) {
	start := time.Date(2026, time.January, 2, 0, 0, 0, 0, time.UTC)
	doseAt := func(offset float64) medicationDose {
		return medicationDose{
			MedicineName: medicationProducts[0].Name, DoseAmount: 2, DoseUnit: "mL",
			AdministeredAt: start.Add(time.Duration(offset * float64(time.Hour))), WeightKg: 12,
		}
	}
	warnings := func(dose medicationDose, history ...medicationDose) string {
		return strings.Join(evaluateMedicationSafety(dose, history).Warnings, "\n")
	}
	requireWarning := func(t *testing.T, got, substring string) {
		t.Helper()
		if !strings.Contains(got, substring) {
			t.Fatalf("warning %q missing from %q", substring, got)
		}
	}
	requireClear := func(t *testing.T, got string) {
		t.Helper()
		if got != "" {
			t.Fatalf("unexpected warnings: %s", got)
		}
	}

	t.Run("exact formulations and weight", func(t *testing.T) {
		dose := doseAt(0)
		requireClear(t, warnings(dose))
		dose.MedicineName = medicationProducts[1].Name
		requireWarning(t, warnings(dose), "说明书对应体重档")
		dose.MedicineName = "美林"
		requireWarning(t, warnings(dose), "毫克数无法确定")
		dose.WeightKg = 0
		requireWarning(t, warnings(dose), "缺少已核实的当次体重")
	})

	t.Run("same ingredient before and after the candidate", func(t *testing.T) {
		dose := doseAt(0)
		for _, offset := range []float64{-5.99, 5.99} {
			other := doseAt(offset)
			other.MedicineName, other.DoseUnit = "Advil", "mg"
			requireWarning(t, warnings(dose, other), "相隔不足")
		}
		requireClear(t, warnings(dose, doseAt(-6)))
		other := doseAt(-6)
		other.MedicineName = "美林"
		requireWarning(t, warnings(dose, other), "累计量可能被低估")
	})

	t.Run("rolling day boundaries", func(t *testing.T) {
		dose := doseAt(0)
		var history []medicationDose
		for _, offset := range []float64{-24, -18, -12, -6, 6, 12, 18, 24} {
			history = append(history, doseAt(offset))
		}
		requireClear(t, warnings(dose, history...))
		history = []medicationDose{doseAt(-10), doseAt(-5), doseAt(5), doseAt(10)}
		requireWarning(t, warnings(dose, history...), "最多有 5 次")
	})

	t.Run("compound uncertain dose, overflow, absolute cap and unsupported medication", func(t *testing.T) {
		dose := doseAt(0)
		dose.MedicineName, dose.DoseUnit, dose.DoseAmount, dose.WeightKg = "扑热息痛", "mg", 2001, 0
		other := doseAt(-1)
		other.MedicineName = "小儿氨酚黄那敏颗粒"
		requireWarning(t, warnings(dose, other), "累计量可能被低估")
		requireWarning(t, warnings(dose), "2000 mg")
		requireWarning(t, strings.Join(evaluateMedicationSafety(dose, nil).Limitations, "\n"), "不要等待症状出现")

		dose.MedicineName, dose.DoseUnit, dose.DoseAmount = "布洛芬", "g", math.MaxFloat64
		requireWarning(t, warnings(dose), "毫克数无法确定")

		dose.MedicineName = "口服补液盐Ⅲ"
		result := evaluateMedicationSafety(dose, nil)
		requireClear(t, strings.Join(result.Warnings, "\n"))
		requireWarning(t, strings.Join(result.Limitations, "\n"), "未提供自动剂量核对")
	})
}
