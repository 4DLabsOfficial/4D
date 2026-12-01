"""Run the pinned standard Brush engine; dataset is already paired/undistorted."""
import sys
import ooosplat_engine

if __name__ == "__main__":
    sys.argv[0] = "brush_app"
    ooosplat_engine.main()
