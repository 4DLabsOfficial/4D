package com.guanzhen.splatcapture.guidance

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

class GuidancePermissionFlowTest {
    @Test fun freshInstallDirectlyRequestsSystemConsent() {
        assertEquals(GuidancePermissionFlow.Action.REQUEST, GuidancePermissionFlow.next(false, false, false))
    }

    @Test fun permissionDialogAndActivityRestoreNeverRequestTwice() {
        for (requested in listOf(false, true)) {
            assertEquals(GuidancePermissionFlow.Action.WAIT, GuidancePermissionFlow.next(false, requested, true))
        }
    }

    @Test fun onlyAnActualGrantStartsGuidance() {
        for (requested in listOf(false, true)) for (pending in listOf(false, true)) {
            assertEquals(GuidancePermissionFlow.Action.START, GuidancePermissionFlow.next(true, requested, pending))
            assertNotEquals(GuidancePermissionFlow.Action.START, GuidancePermissionFlow.next(false, requested, pending))
        }
    }

    @Test fun denialReturnsWithoutAPermissionPageOrPromptLoop() {
        assertEquals(GuidancePermissionFlow.Action.RETURN, GuidancePermissionFlow.next(false, true, false))
    }

    @Test fun revocationAfterGrantDoesNotInitializeWithoutPermission() {
        assertEquals(GuidancePermissionFlow.Action.START, GuidancePermissionFlow.next(true, true, false))
        assertEquals(GuidancePermissionFlow.Action.RETURN, GuidancePermissionFlow.next(false, true, false))
    }

    @Test fun completeFreshInstallConsentSequence() {
        assertEquals(GuidancePermissionFlow.Action.REQUEST, GuidancePermissionFlow.next(false, false, false))
        assertEquals(GuidancePermissionFlow.Action.WAIT, GuidancePermissionFlow.next(false, true, true))
        assertEquals(GuidancePermissionFlow.Action.START, GuidancePermissionFlow.next(true, true, false))
    }
}
