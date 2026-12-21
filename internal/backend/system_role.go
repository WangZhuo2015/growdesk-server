package backend

// A system role governs account protection and model configuration only.
// It grants no family or baby membership, record access, or local admin role.
const systemAdminUsername = "wangzhuo"

func isSystemAdmin(username string) bool {
	return username == systemAdminUsername
}

// The caller and target must come from the verified session and the active
// membership row under the family lock. New grants are checked separately.
func protectSystemMembership(callerID, targetID, targetUsername string) error {
	if callerID != targetID && isSystemAdmin(targetUsername) {
		return apiError(403, "FORBIDDEN", "Only the system administrator can change their own membership")
	}
	return nil
}
