"""Thin offline wrapper around the UPSTREAM elevation_mapping_cupy core (leggedrobotics, MIT, @20a8a26b).
No ROS. Upstream code is imported unchanged from the clone; parameters = upstream config/core/core_param.yaml
except where overridden (listed in OVERRIDES and echoed into results)."""
from __future__ import annotations

import os, sys
from pathlib import Path

import numpy as np

EMC = Path(os.environ.get("EMC_SRC", "/media/liang/E/navbench-wt/src/elevation_mapping_cupy/elevation_mapping_cupy"))
sys.path.insert(0, str(EMC / "script"))


def make(overrides: dict | None = None):
    import yaml
    from elevation_mapping_cupy import elevation_mapping, parameter
    cfg = yaml.safe_load((EMC / "config/core/core_param.yaml").read_text())
    p = parameter.Parameter(use_chainer=False, weight_file=str(EMC / "config/core/weights.dat"),
                            plugin_config_file=str(EMC / "config/core/plugin_config.yaml"))
    names = set(p.get_names())
    for k, v in cfg.items():
        if k in names and k not in ("weight_file", "plugin_config_file"):
            p.set_value(k, v)
    for k, v in (overrides or {}).items():
        p.set_value(k, v)
    p.subscriber_cfg = {"front_lidar": {"channels": [], "data_type": "pointcloud", "topic_name": "-"}}
    p.additional_layers, p.fusion_algorithms = [], []
    p.update()
    return elevation_mapping.ElevationMap(p), p


def layer(m, name):
    out = np.zeros((m.cell_n - 2, m.cell_n - 2), np.float32)
    m.get_map_with_name_ref(name, out)
    return out
