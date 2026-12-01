package com.guanzhen.splatcapture.guidance

/** One system consent request per entry; only real permission checks can start AR. */
internal object GuidancePermissionFlow {
    enum class Action { REQUEST, WAIT, START, RETURN }

    fun next(granted: Boolean, requested: Boolean, pending: Boolean): Action = when {
        granted -> Action.START
        pending -> Action.WAIT
        !requested -> Action.REQUEST
        else -> Action.RETURN
    }
}
