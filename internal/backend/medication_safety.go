package backend

import (
	"context"
	_ "embed"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Shared with the Baby Panel evaluator and verified against the same fixtures.
//
//go:embed medication_catalog.json
var medicationCatalogJSON []byte

type medicationProduct struct {
	Name          string       `json:"name"`
	Ingredient    string       `json:"ingredient"`
	Aliases       []string     `json:"aliases"`
	MgPerMl       float64      `json:"mgPerMl"`
	MinHours      int          `json:"minHours"`
	MaxCount      int          `json:"maxCount"`
	MaxSingleMgKg float64      `json:"maxSingleMgKg"`
	MaxDailyMgKg  float64      `json:"maxDailyMgKg"`
	MaxDailyMg    float64      `json:"maxDailyMg"`
	WeightBands   [][3]float64 `json:"weightBands"`
}

var medicationProducts, medicationRules = loadMedicationProducts()

func loadMedicationProducts() ([]medicationProduct, []medicationProduct) {
	var products, rules []medicationProduct
	if err := json.Unmarshal(medicationCatalogJSON, &products); err != nil {
		panic("invalid embedded medication catalog: " + err.Error())
	}
	seen := make(map[string]bool)
	for _, product := range products {
		if !seen[product.Ingredient] && product.MaxCount > 0 {
			rules = append(rules, product)
		}
		seen[product.Ingredient] = true
	}
	return products, rules
}

type medicationDose struct {
	MedicineName   string    `json:"medicineName"`
	DoseAmount     float64   `json:"doseAmount"`
	DoseUnit       string    `json:"doseUnit"`
	AdministeredAt time.Time `json:"administeredAt"`
	WeightKg       float64   `json:"weightKg,omitempty"`
}

type medicationSafetyResult struct {
	Warnings    []string `json:"warnings"`
	Limitations []string `json:"limitations"`
}

const medicationWindow = 24 * time.Hour

func normalizedMedicationText(value string) string {
	return strings.ToLower(strings.TrimSpace(value))
}

func (product medicationProduct) matches(name string) bool {
	for _, alias := range product.Aliases {
		if strings.Contains(name, alias) {
			return true
		}
	}
	return false
}

func medicationFormulation(name string) *medicationProduct {
	for i := range medicationProducts {
		product := &medicationProducts[i]
		if normalizedMedicationText(product.Name) == name {
			return product
		}
	}
	return nil
}

func compoundMedication(name string) bool {
	for _, term := range []string{"复方", "氨酚", "布洛伪麻", "cold", "flu"} {
		if strings.Contains(name, term) {
			return true
		}
	}
	if strings.Contains(strings.ReplaceAll(name, "泰诺林", ""), "泰诺") {
		return true
	}
	count := 0
	for _, rule := range medicationRules {
		if rule.matches(name) {
			count++
		}
	}
	return count > 1
}

func doseMilligrams(dose medicationDose, rule medicationProduct) (float64, bool) {
	name := normalizedMedicationText(dose.MedicineName)
	if compoundMedication(name) {
		return 0, false
	}
	var mg float64
	switch normalizedMedicationText(dose.DoseUnit) {
	case "mg", "毫克":
		mg = dose.DoseAmount
	case "g", "克":
		mg = dose.DoseAmount * 1000
	case "ml", "毫升":
		product := medicationFormulation(name)
		if product == nil || product.Ingredient != rule.Ingredient || product.MgPerMl <= 0 {
			return 0, false
		}
		mg = dose.DoseAmount * product.MgPerMl
	default:
		return 0, false
	}
	if math.IsNaN(mg) || math.IsInf(mg, 0) {
		return 0, false
	}
	return mg, true
}

type timedMedicationDose struct {
	at time.Time
	mg float64
}

// Consider every half-open rolling day containing the candidate dose, including later records on backfill.
func maxMedicationInWindow(entries []timedMedicationDose, administration time.Time) (int, float64) {
	sort.SliceStable(entries, func(i, j int) bool { return entries[i].at.Before(entries[j].at) })
	left, count := 0, 0
	var sum, maxMg float64
	for right, entry := range entries {
		sum += entry.mg
		for entry.at.Sub(entries[left].at) >= medicationWindow {
			sum -= entries[left].mg
			left++
		}
		if !entry.at.Before(administration) && entry.at.Sub(administration) < medicationWindow {
			count = max(count, right-left+1)
			maxMg = math.Max(maxMg, sum)
		}
	}
	return count, maxMg
}

func evaluateMedicationSafety(input medicationDose, history []medicationDose) medicationSafetyResult {
	result := medicationSafetyResult{Warnings: []string{}, Limitations: []string{}}
	name := normalizedMedicationText(input.MedicineName)
	product := medicationFormulation(name)
	weight := input.WeightKg
	checked := false
	for _, rule := range medicationRules {
		if !rule.matches(name) {
			continue
		}
		checked = true
		ingredient := rule.Ingredient
		mg, knownMg := doseMilligrams(input, rule)
		if product == nil {
			result.Limitations = append(result.Limitations, fmt.Sprintf("尚未匹配%s的具体制剂说明书；请逐项核对药盒浓度、年龄和用量。", ingredient))
		}
		if !knownMg {
			result.Warnings = append(result.Warnings, fmt.Sprintf("%s的有效成分毫克数无法确定。请核对制剂、浓度及单位，复方药需逐项核对成分。", ingredient))
		}
		if weight <= 0 || math.IsNaN(weight) || math.IsInf(weight, 0) {
			result.Warnings = append(result.Warnings, fmt.Sprintf("缺少已核实的当次体重，无法检查%s单次和累计剂量。", ingredient))
		} else {
			if knownMg && mg > weight*rule.MaxSingleMgKg+1e-8 {
				result.Warnings = append(result.Warnings, fmt.Sprintf("%s超过单次体重筛查上限（%g mg/kg）。", ingredient, rule.MaxSingleMgKg))
			}
			if product != nil && product.MgPerMl > 0 {
				var matched bool
				for _, band := range product.WeightBands {
					if weight >= band[0] && weight <= band[1] {
						matched = true
						if knownMg && mg > band[2]*product.MgPerMl+1e-8 {
							result.Warnings = append(result.Warnings, "超过该制剂说明书对应体重档的单次用量。")
						}
						break
					}
				}
				if !matched {
					result.Warnings = append(result.Warnings, "该体重未落在此规格说明书的儿童体重档内，请与医生或药师核对。")
				}
			}
		}

		entries := make([]timedMedicationDose, 0, len(history)+1)
		var tooClose, unknownNearby bool
		for _, dose := range history {
			if !rule.matches(normalizedMedicationText(dose.MedicineName)) {
				continue
			}
			elapsed := dose.AdministeredAt.Sub(input.AdministeredAt).Abs()
			if elapsed >= medicationWindow {
				continue
			}
			if elapsed < time.Duration(rule.MinHours)*time.Hour {
				tooClose = true
			}
			amount, known := doseMilligrams(dose, rule)
			if !known {
				unknownNearby = true
			}
			entries = append(entries, timedMedicationDose{dose.AdministeredAt, amount})
		}
		if tooClose {
			result.Warnings = append(result.Warnings, fmt.Sprintf("与另一笔%s记录相隔不足 %d 小时，请核对是否重复给药。", ingredient, rule.MinHours))
		}
		if unknownNearby {
			result.Warnings = append(result.Warnings, fmt.Sprintf("附近有%s记录的有效成分量不明，24 小时累计量可能被低估。", ingredient))
		}
		entries = append(entries, timedMedicationDose{input.AdministeredAt, mg})
		count, maxMg := maxMedicationInWindow(entries, input.AdministeredAt)
		if count > rule.MaxCount {
			result.Warnings = append(result.Warnings, fmt.Sprintf("计入本次后，滚动 24 小时内%s最多有 %d 次，超过 %d 次。", ingredient, count, rule.MaxCount))
		}
		if rule.MaxDailyMg > 0 && maxMg > rule.MaxDailyMg+1e-8 {
			result.Warnings = append(result.Warnings, fmt.Sprintf("%s在滚动 24 小时内超过儿童累计量警戒线（%g mg）。", ingredient, rule.MaxDailyMg))
		}
		if weight > 0 && maxMg > weight*rule.MaxDailyMgKg+1e-8 {
			result.Warnings = append(result.Warnings, fmt.Sprintf("%s在滚动 24 小时内超过本面板的累计量警戒线（%g mg/kg）。", ingredient, rule.MaxDailyMgKg))
		}
	}
	if checked {
		result.Limitations = append(result.Limitations, "仅核对已录入且可识别的成分。请另核对年龄、过敏、基础病、未登记的药物，以及瓶身说明书或医嘱中更严格的要求。")
	} else {
		result.Limitations = append(result.Limitations, "该药暂未提供自动剂量核对。请核对药盒、医嘱和其他照护者的给药记录。")
	}
	if len(result.Warnings) > 0 {
		result.Limitations = append(result.Limitations, "若已经服药且怀疑超量，请携药品包装立即就医，不要等待症状出现。")
	}
	return result
}

type medicationSafetyOptions struct {
	Acknowledged bool
	WeightKg     float64
}

func readMedicationSafetyOptions(body Object) (medicationSafetyOptions, error) {
	var options medicationSafetyOptions
	if raw, supplied := body["acknowledgeActualAdministration"]; supplied {
		var valid bool
		options.Acknowledged, valid = raw.(bool)
		if !valid {
			return options, invalid("实际服用确认必须为布尔值")
		}
	}
	if raw, supplied := body["weightKg"]; supplied {
		var err error
		options.WeightKg, err = strconv.ParseFloat(text(raw), 64)
		if err != nil || math.IsNaN(options.WeightKg) || math.IsInf(options.WeightKg, 0) || options.WeightKg <= 0 {
			return options, invalid("核对体重必须为大于 0 的数字（kg）")
		}
	}
	return options, nil
}

func checkMedicationMutation(ctx context.Context, q Querier, scope Scope, id string, options medicationSafetyOptions, values, existing Object) (*medicationSafetyResult, error) {
	mergedValue := func(key string) any {
		if value, supplied := values[key]; supplied {
			return value
		}
		return existing[key]
	}
	input := medicationDose{MedicineName: text(mergedValue("medicine_name")), DoseUnit: text(mergedValue("dose_unit"))}
	var err error
	input.AdministeredAt, err = asTime(mergedValue("administered_at"))
	if err != nil {
		return nil, invalid("Invalid administeredAt")
	}
	input.DoseAmount, err = strconv.ParseFloat(text(mergedValue("dose_amount")), 64)
	if err != nil {
		return nil, invalid("Invalid doseAmount")
	}
	input.WeightKg = options.WeightKg

	// The caller holds the family write lock. Read the full time window before committing a change.
	rows, err := q.Query(ctx, `SELECT medicine_name,dose_amount,dose_unit,administered_at FROM medication_records
		WHERE family_id=$1 AND baby_id=$2 AND deleted_at IS NULL AND id<>$3
		AND administered_at >= $4 AND administered_at <= $5 ORDER BY administered_at,id`,
		scope.FamilyID, scope.BabyID, id, input.AdministeredAt.Add(-medicationWindow), input.AdministeredAt.Add(medicationWindow))
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var history []medicationDose
	for rows.Next() {
		var dose medicationDose
		if err = rows.Scan(&dose.MedicineName, &dose.DoseAmount, &dose.DoseUnit, &dose.AdministeredAt); err != nil {
			return nil, err
		}
		history = append(history, dose)
	}
	if err = rows.Err(); err != nil {
		return nil, err
	}
	safety := evaluateMedicationSafety(input, history)
	if len(safety.Warnings) > 0 && !options.Acknowledged {
		return nil, &APIError{Status: 409, Code: "MEDICATION_SAFETY_CONFIRMATION_REQUIRED", Message: "请核对提示并确认这是已经发生的用药记录", Details: safety}
	}
	return &safety, nil
}
