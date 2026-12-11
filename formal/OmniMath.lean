import Mathlib

namespace OCAF.OmniMath

theorem add_zero_identity (n : Nat) : n + 0 = n := by simp

theorem add_commutativity (a b : Nat) : a + b = b + a := by omega

theorem bounded_succ (n limit : Nat) (h : n < limit) : n + 1 <= limit := by omega

theorem conjunction_projection (p q : Prop) (h : p ∧ q) : p := h.1

end OCAF.OmniMath
