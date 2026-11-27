// SPDX-License-Identifier: MIT
export function refund(shipped: boolean, paid: number) {
    return shipped ? 0 : paid;
}
