package com.guanzhen.splatcapture;

import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.Test;
import org.junit.runner.RunWith;
import static androidx.test.espresso.Espresso.onView;
import static androidx.test.espresso.action.ViewActions.click;
import static androidx.test.espresso.assertion.ViewAssertions.doesNotExist;
import static androidx.test.espresso.assertion.ViewAssertions.matches;
import static androidx.test.espresso.matcher.RootMatchers.isDialog;
import static androidx.test.espresso.matcher.ViewMatchers.isDisplayed;
import static androidx.test.espresso.matcher.ViewMatchers.withText;
import static org.junit.Assert.assertEquals;

@RunWith(AndroidJUnit4.class)
public final class ArCoreCapturePromptTest {
    @Test public void missingShowsOnlyInstallOrCancelAndCancelDoesNotOpenAnything() {
        AtomicInteger installs = new AtomicInteger(), dismissed = new AtomicInteger();
        try (ActivityScenario<MainActivity> scenario = ActivityScenario.launch(MainActivity.class)) {
            // A cold start must not show this dialog on its own.
            onView(withText("Not installed ARCore")).check(doesNotExist());
            scenario.onActivity(activity -> ArCoreCaptureGate.showPrompt(activity,
                ArCoreCaptureGate.Action.INSTALL, installs::incrementAndGet, dismissed::incrementAndGet));
            onView(withText("Not installed ARCore")).inRoot(isDialog()).check(matches(isDisplayed()));
            onView(withText("Go to installation")).inRoot(isDialog()).check(matches(isDisplayed()));
            onView(withText("It’s a regular shooting.")).inRoot(isDialog()).check(doesNotExist());
            onView(withText("Cancel")).inRoot(isDialog()).perform(click());
            assertEquals(0, installs.get());
            assertEquals(1, dismissed.get());
        }
    }

    @Test public void updateOpensTheInstallerOnlyAfterExplicitTap() {
        AtomicInteger installs = new AtomicInteger(), dismissed = new AtomicInteger();
        try (ActivityScenario<MainActivity> scenario = ActivityScenario.launch(MainActivity.class)) {
            scenario.onActivity(activity -> ArCoreCaptureGate.showPrompt(activity,
                ArCoreCaptureGate.Action.UPDATE, installs::incrementAndGet, dismissed::incrementAndGet));
            onView(withText("Update required ARCore")).inRoot(isDialog()).check(matches(isDisplayed()));
            assertEquals(0, installs.get());
            onView(withText("Go to Update")).inRoot(isDialog()).perform(click());
            assertEquals(1, installs.get());
            assertEquals(1, dismissed.get());
        }
    }

    @Test public void unsupportedDeviceCanDismissWithoutAnInstallOffer() {
        AtomicInteger installs = new AtomicInteger(), dismissed = new AtomicInteger();
        try (ActivityScenario<MainActivity> scenario = ActivityScenario.launch(MainActivity.class)) {
            scenario.onActivity(activity -> ArCoreCaptureGate.showPrompt(activity,
                ArCoreCaptureGate.Action.UNSUPPORTED, installs::incrementAndGet, dismissed::incrementAndGet));
            onView(withText("This device is not supported ARCore")).inRoot(isDialog()).check(matches(isDisplayed()));
            onView(withText("Go to installation")).inRoot(isDialog()).check(doesNotExist());
            onView(withText("It’s a regular shooting.")).inRoot(isDialog()).check(doesNotExist());
            onView(withText("Got it.")).inRoot(isDialog()).perform(click());
            assertEquals(0, installs.get());
            assertEquals(1, dismissed.get());
        }
    }
}
