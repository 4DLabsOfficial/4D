package com.guanzhen.splatcapture;

import com.google.ar.core.ArCoreApk.Availability;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public final class ArCoreCaptureGateTest {
    @Test public void installedDevicesOpenTheGuideDirectly() {
        assertEquals(ArCoreCaptureGate.Action.OPEN_GUIDE,
            ArCoreCaptureGate.actionFor(Availability.SUPPORTED_INSTALLED, true));
    }

    @Test public void distinguishesMissingOldAndUnsupported() {
        assertEquals(ArCoreCaptureGate.Action.INSTALL,
            ArCoreCaptureGate.actionFor(Availability.SUPPORTED_NOT_INSTALLED, false));
        assertEquals(ArCoreCaptureGate.Action.UPDATE,
            ArCoreCaptureGate.actionFor(Availability.SUPPORTED_APK_TOO_OLD, true));
        assertEquals(ArCoreCaptureGate.Action.UNSUPPORTED,
            ArCoreCaptureGate.actionFor(Availability.UNSUPPORTED_DEVICE_NOT_CAPABLE, true));
    }

    @Test public void offlineOrTimedOutChecksDoNotBlockAnInstalledDevice() {
        for (Availability state : new Availability[]{null, Availability.UNKNOWN_ERROR,
                Availability.UNKNOWN_CHECKING, Availability.UNKNOWN_TIMED_OUT}) {
            assertEquals(ArCoreCaptureGate.Action.OPEN_GUIDE, ArCoreCaptureGate.actionFor(state, true));
            assertEquals(ArCoreCaptureGate.Action.INSTALL, ArCoreCaptureGate.actionFor(state, false));
        }
    }
}
