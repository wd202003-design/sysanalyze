// SPDX-License-Identifier: Apache-2.0
class Orders {
    static int refund(boolean shipped, int paid) {
        return shipped ? 0 : paid;
    }
    static int maximum(int a, int b) {
        return a > b ? a : b;
    }
    static void dispatch(java.util.Map<String, Runnable> handlers, String event) {
        handlers.get(event).run();
    }
}
