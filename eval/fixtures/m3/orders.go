// SPDX-License-Identifier: MIT
package orders

func Refund(shipped bool, paid int) int {
 if shipped { return 0 }
 return paid
}

func Maximum(a, b int) int {
 if a > b { return a }
 return b
}

func Dispatch(handlers map[string]func(), event string) {
 handlers[event]()
}
