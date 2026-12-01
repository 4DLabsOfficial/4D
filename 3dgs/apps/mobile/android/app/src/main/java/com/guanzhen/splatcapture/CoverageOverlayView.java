package com.guanzhen.splatcapture;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.util.AttributeSet;
import android.view.View;
import java.util.Collections;
import java.util.List;

/** Draws tracked scene points as a live multiview-coverage heat map. */
public final class CoverageOverlayView extends View {
    public record Dot(float x, float y, int coverageLevel, float confidence) {}

    private final Paint gridPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint framePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint pointPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint labelPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final RectF captureFrame = new RectF();
    private volatile List<Dot> dots = Collections.emptyList();

    public CoverageOverlayView(Context context) {
        super(context);
        initialize();
    }

    public CoverageOverlayView(Context context, AttributeSet attrs) {
        super(context, attrs);
        initialize();
    }

    private void initialize() {
        setWillNotDraw(false);
        gridPaint.setColor(Color.argb(52, 255, 255, 255));
        gridPaint.setStrokeWidth(dp(1.0f));
        framePaint.setColor(Color.argb(150, 121, 239, 181));
        framePaint.setStyle(Paint.Style.STROKE);
        framePaint.setStrokeWidth(dp(1.5f));
        labelPaint.setColor(Color.WHITE);
        labelPaint.setTextSize(dp(11.0f));
        labelPaint.setShadowLayer(dp(3.0f), 0.0f, dp(1.0f), Color.BLACK);
    }

    public void setDots(List<Dot> nextDots) {
        dots = List.copyOf(nextDots);
        postInvalidateOnAnimation();
    }

    public void clearDots() {
        dots = Collections.emptyList();
        postInvalidateOnAnimation();
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        float width = getWidth();
        float height = getHeight();

        // A light thirds grid helps the operator keep surfaces in frame without obscuring detail.
        canvas.drawLine(width / 3.0f, 0.0f, width / 3.0f, height, gridPaint);
        canvas.drawLine(width * 2.0f / 3.0f, 0.0f, width * 2.0f / 3.0f, height, gridPaint);
        canvas.drawLine(0.0f, height / 3.0f, width, height / 3.0f, gridPaint);
        canvas.drawLine(0.0f, height * 2.0f / 3.0f, width, height * 2.0f / 3.0f, gridPaint);

        float insetX = width * 0.09f;
        float insetY = height * 0.15f;
        captureFrame.set(insetX, insetY, width - insetX, height - insetY);
        canvas.drawRoundRect(
            captureFrame,
            dp(18.0f),
            dp(18.0f),
            framePaint
        );

        for (Dot dot : dots) {
            pointPaint.setColor(colorForLevel(dot.coverageLevel(), dot.confidence()));
            float radius = dot.coverageLevel() == VisualGuidanceEngine.COVERAGE_GOOD ? dp(2.8f) : dp(2.3f);
            canvas.drawCircle(dot.x(), dot.y(), radius, pointPaint);
        }

        float legendY = height - dp(118.0f);
        drawLegendItem(canvas, dp(18.0f), legendY, Color.rgb(255, 112, 96), "To be completed");
        drawLegendItem(canvas, dp(84.0f), legendY, Color.rgb(255, 193, 92), "Undercovered");
        drawLegendItem(canvas, dp(170.0f), legendY, Color.rgb(121, 239, 181), "Effective Overwrite");
    }

    private void drawLegendItem(Canvas canvas, float x, float y, int color, String label) {
        pointPaint.setColor(color);
        canvas.drawCircle(x, y, dp(3.5f), pointPaint);
        canvas.drawText(label, x + dp(7.0f), y + dp(3.5f), labelPaint);
    }

    private int colorForLevel(int level, float confidence) {
        int alpha = Math.max(105, Math.min(225, Math.round(95.0f + confidence * 140.0f)));
        return switch (level) {
            case VisualGuidanceEngine.COVERAGE_GOOD -> Color.argb(alpha, 121, 239, 181);
            case VisualGuidanceEngine.COVERAGE_PARTIAL -> Color.argb(alpha, 255, 193, 92);
            default -> Color.argb(alpha, 255, 112, 96);
        };
    }

    private float dp(float value) {
        return value * getResources().getDisplayMetrics().density;
    }
}
