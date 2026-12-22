from contextlib import contextmanager
import json, os, socket, sys
from pathlib import Path


@contextmanager
def slot(role, env=None):
    if not os.environ.get("SPLAT_PHASE_SOCKET"):
        yield os.environ.get("GPU", "0")
        return
    job = os.environ["SPLAT_PHASE_JOB"]
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(os.environ["SPLAT_PHASE_SOCKET"])
        client.sendall(json.dumps([job, role, os.getpid()]).encode() + b"\n")
        reply = client.recv(12)
        if reply != b"cpu" and reply.decode() not in os.environ["SPLAT_PHASE_DEVICES"].split(","):
            raise RuntimeError("No valid stage assignment")
        gpu = reply.decode()
        if gpu != "cpu":
            for current in (os.environ, env):
                if current is not None:
                    current.update(
                        GPU=gpu,
                        CUDA_VISIBLE_DEVICES=gpu,
                        CUDA_DEVICE_ORDER="PCI_BUS_ID",
                    )
        try:
            yield gpu
        finally:
            client.sendall(b"E")
            if client.recv(1) != b"K":
                raise RuntimeError("Lost scheduler while releasing phase")


def guarded_main(main):
    name = Path(sys.argv[0]).name
    args = sys.argv[1:]
    role = None
    if not any(x in ("-h", "--help", "--version") for x in args):
        if name == "brush_app":
            role = "training"
        elif name == "colmap" and args:
            role = {
                "feature_extractor": "native_sift_extraction",
                "database_creator": None,
                "exhaustive_matcher": "main_feature_matching",
                "image_undistorter": "cpu_verification",
            }.get(args[0])
    if not role or not os.environ.get("SPLAT_PHASE_SOCKET"):
        return main()
    with slot(role):
        child = os.fork()
        if child == 0:
            try:
                main()
            except SystemExit as ex:
                os._exit(int(ex.code or 0))
            except BaseException:
                import traceback

                traceback.print_exc()
                os._exit(1)
            os._exit(0)
        _, status = os.waitpid(child, 0)
        if status:
            raise SystemExit(1)
