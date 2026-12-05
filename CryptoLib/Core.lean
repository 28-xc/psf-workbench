import Mathlib

namespace CryptoLib

def weight {α : Type*} (s : Finset α) (f : α → Bool) : ℕ :=
  (s.filter (fun x => f x = true)).card

def balanced {α : Type*} (s : Finset α) (f : α → Bool) : Prop :=
  2 * weight s f = s.card

def sign (b : Bool) : ℤ := if b then -1 else 1

def walshSum {α : Type*} (s : Finset α) (f character : α → Bool) : ℤ :=
  ∑ x ∈ s, sign (Bool.xor (f x) (character x))

def xorDerivative (f : ℕ → Bool) (mask input : ℕ) : Bool :=
  Bool.xor (f input) (f (Nat.xor input mask))

theorem weight_false {α : Type*} (s : Finset α) :
    weight s (fun _ => false) = 0 := by simp [weight]

theorem weight_true {α : Type*} (s : Finset α) :
    weight s (fun _ => true) = s.card := by simp [weight]

theorem sign_sq (b : Bool) : sign b ^ 2 = 1 := by cases b <;> decide

theorem walshSum_zero {α : Type*} (s : Finset α) (f : α → Bool) :
    walshSum s f (fun _ => false) = ∑ x ∈ s, sign (f x) := by
  simp [walshSum]

end CryptoLib
