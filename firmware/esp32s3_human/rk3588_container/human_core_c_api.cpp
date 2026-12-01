#include "human_tracker.hpp"

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <vector>

#ifdef _WIN32
#define HUMAN_API extern "C" __declspec(dllexport)
#else
#define HUMAN_API extern "C" __attribute__((visibility("default")))
#endif

namespace {

struct HumanCellInputC {
    uint16_t cell;
    uint16_t range_mm;
    float x;
    float y;
    float z;
};

struct HumanTrackC {
    uint32_t track_id;
    uint8_t locked_human;
    uint8_t measured_this_frame;
    uint8_t baseline_ready;
    uint8_t fall_state;
    uint8_t fall_reason;
    uint8_t pad[3];
    int32_t point_count;
    int32_t box[4];  // [c0, r0, c1, r1] matching ESP32-S3 Protocol 2 & WebUI
    float xyz_m[3];
    float range_m;
    float height_m;
    float h_p05;
    float h_p95;
    float horiz_m;
    float aspect;
    float drop_m;
    float vel_mps;
    float acc_mps2;
    float peak_down_vel;
    float peak_down_acc;
    float horiz_speed_mps;
    float low_sec;
    float still_sec;
    float world_xyz_m[3];
    float world_bbox_min[3];
    float world_bbox_max[3];
};

struct HumanStepResultC {
    uint32_t ok;
    int32_t frame_index;
    int32_t valid_cells;
    int32_t fg_seed_cells;
    int32_t candidate_count;
    int32_t locked_count;
    int32_t tentative_count;
    int32_t fall_suspected_count;
    uint32_t total_tracks;
};

struct HumanVoxelTrackHeaderC {
    uint32_t track_id;
    uint32_t voxel_offset;
    uint32_t voxel_count;
    uint32_t raw_point_count;
    float world_center[3];
    float world_min[3];
    float world_max[3];
};

static_assert(sizeof(HumanCellInputC) == 16, "HumanCellInputC ABI size must be 16 bytes");
static_assert(sizeof(HumanTrackC) == 136, "HumanTrackC ABI size must be 136 bytes");
static_assert(sizeof(HumanStepResultC) == 36, "HumanStepResultC ABI size must be 36 bytes");
static_assert(sizeof(HumanVoxelTrackHeaderC) == 52, "HumanVoxelTrackHeaderC ABI size must be 52 bytes");

inline float dot3_c(human_s3::Vec3f a, human_s3::Vec3f b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

inline float dot3_pt_c(human_s3::Point3f a, human_s3::Vec3f b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

inline human_s3::Vec3f cross3_c(human_s3::Vec3f a, human_s3::Vec3f b) {
    return {
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    };
}

inline human_s3::Vec3f normalize3_c(human_s3::Vec3f v) {
    const float n = std::sqrt(dot3_c(v, v));
    if (n < 1e-6f) {
        return {0.0f, 0.0f, 1.0f};
    }
    const float inv = 1.0f / n;
    return {v.x * inv, v.y * inv, v.z * inv};
}

inline uint64_t pack_voxel_key(int16_t ix, int16_t iy, int16_t iz) {
    const uint64_t ux = static_cast<uint16_t>(ix);
    const uint64_t uy = static_cast<uint16_t>(iy);
    const uint64_t uz = static_cast<uint16_t>(iz);
    return (ux << 32) | (uy << 16) | uz;
}

inline uint32_t hash_voxel_key(uint64_t k) {
    k ^= k >> 33;
    k *= 0xff51afd7ed558ccdULL;
    k ^= k >> 33;
    return static_cast<uint32_t>(k);
}

struct GenerationHashSet {
    std::vector<uint64_t> keys;
    std::vector<uint32_t> gens;
    uint32_t mask = 0;
    uint32_t gen = 1;

    explicit GenerationHashSet(uint32_t pow2_size)
        : keys(pow2_size, 0), gens(pow2_size, 0), mask(pow2_size - 1u), gen(1) {}

    void clear() {
        ++gen;
        if (gen == 0) {
            std::fill(gens.begin(), gens.end(), 0u);
            gen = 1;
        }
    }

    bool insert(uint64_t key) {
        uint32_t idx = hash_voxel_key(key) & mask;
        for (uint32_t probe = 0; probe <= mask; ++probe) {
            if (gens[idx] != gen) {
                gens[idx] = gen;
                keys[idx] = key;
                return true;
            }
            if (keys[idx] == key) {
                return false;
            }
            idx = (idx + 1u) & mask;
        }
        return false;
    }
};

struct NativeHumanHandle {
    std::vector<human_s3::Point3f> points;
    std::vector<uint16_t> cur_range_mm;
    std::vector<uint16_t> bg_far_mm;
    std::vector<uint16_t> prev_range_mm;
    std::vector<uint8_t> cell_flags;
    std::vector<uint16_t> bfs_queue;
    std::unique_ptr<human_s3::HumanTracker> tracker;

    human_s3::FrameResult last_result{};
    std::vector<HumanTrackC> last_tracks;

    // Unified world leveling frame (z = 0 is floor when offset_m is set)
    human_s3::Vec3f world_n_up{0.0f, 0.0f, 1.0f};
    human_s3::Vec3f world_u_axis{1.0f, 0.0f, 0.0f};
    human_s3::Vec3f world_v_axis{0.0f, 1.0f, 0.0f};
    float world_offset_m = 0.0f;

    // Pre-allocated hash tables (zero per-frame heap allocation)
    GenerationHashSet human_vox_set{4096};
    GenerationHashSet static_vox_set{65536};

    NativeHumanHandle(float pitch_deg, float roll_deg, bool planar_veto, bool vertical_lock)
        : points(human_s3::kCells),
          cur_range_mm(human_s3::kCells, 0),
          bg_far_mm(human_s3::kCells, 0),
          prev_range_mm(human_s3::kCells, 0),
          cell_flags(human_s3::kCells, 0),
          bfs_queue(human_s3::kCells, 0) {
        human_s3::Workspace ws{};
        ws.points = points.data();
        ws.cur_range_mm = cur_range_mm.data();
        ws.bg_far_mm = bg_far_mm.data();
        ws.prev_range_mm = prev_range_mm.data();
        ws.cell_flags = cell_flags.data();
        ws.bfs_queue = bfs_queue.data();

        human_s3::Config cfg{};
        cfg.gravity_up = human_s3::Config::gravity_up_from_pitch_roll(pitch_deg, roll_deg);
        cfg.enable_planar_surface_veto = planar_veto;
        cfg.enable_vertical_articulation_lock = vertical_lock;
        tracker = std::make_unique<human_s3::HumanTracker>(ws, cfg);
        last_tracks.reserve(human_s3::kMaxTracks);
        update_world_basis(cfg.gravity_up, 0.0f);
    }

    void update_world_basis(human_s3::Vec3f normal, float offset_m) {
        world_n_up = normalize3_c(normal);
        const human_s3::Vec3f ref = (std::fabs(world_n_up.x) < 0.8f)
                                        ? human_s3::Vec3f{1.0f, 0.0f, 0.0f}
                                        : human_s3::Vec3f{0.0f, 1.0f, 0.0f};
        world_v_axis = normalize3_c(cross3_c(world_n_up, ref));
        world_u_axis = normalize3_c(cross3_c(world_v_axis, world_n_up));
        world_offset_m = std::isfinite(offset_m) ? offset_m : 0.0f;
    }

    inline void to_world(human_s3::Point3f pt, float& wx, float& wy, float& wz) const {
        wx = dot3_pt_c(pt, world_u_axis);
        wy = dot3_pt_c(pt, world_v_axis);
        wz = dot3_pt_c(pt, world_n_up) + world_offset_m;
    }
};

}  // namespace

HUMAN_API void* human_tracker_create(float mount_pitch_deg,
                                     float mount_roll_deg,
                                     int enable_planar_veto,
                                     int enable_vertical_lock) {
    try {
        return new NativeHumanHandle(mount_pitch_deg, mount_roll_deg,
                                     enable_planar_veto != 0, enable_vertical_lock != 0);
    } catch (...) {
        return nullptr;
    }
}

HUMAN_API void human_tracker_destroy(void* raw_handle) {
    delete static_cast<NativeHumanHandle*>(raw_handle);
}

HUMAN_API void human_tracker_reset(void* raw_handle) {
    if (!raw_handle) {
        return;
    }
    auto* handle = static_cast<NativeHumanHandle*>(raw_handle);
    handle->tracker->reset();
    handle->last_tracks.clear();
}

HUMAN_API void human_tracker_set_gravity_up(void* raw_handle, float gx, float gy, float gz) {
    if (!raw_handle) {
        return;
    }
    auto* handle = static_cast<NativeHumanHandle*>(raw_handle);
    handle->tracker->set_gravity_up({gx, gy, gz});
    handle->update_world_basis({gx, gy, gz}, handle->world_offset_m);
}

HUMAN_API void human_tracker_set_world_plane(void* raw_handle,
                                             float nx,
                                             float ny,
                                             float nz,
                                             float offset_m) {
    if (!raw_handle) {
        return;
    }
    auto* handle = static_cast<NativeHumanHandle*>(raw_handle);
    handle->tracker->set_gravity_up({nx, ny, nz});
    handle->update_world_basis({nx, ny, nz}, offset_m);
}

HUMAN_API void human_tracker_info(size_t* out_workspace_bytes, size_t* out_tracker_bytes) {
    if (out_workspace_bytes) {
        *out_workspace_bytes = human_s3::HumanTracker::workspace_bytes();
    }
    if (out_tracker_bytes) {
        *out_tracker_bytes = human_s3::HumanTracker::tracker_object_bytes();
    }
}

HUMAN_API const char* human_fall_state_name(uint8_t state) {
    return human_s3::fall_state_name(static_cast<human_s3::FallState>(state));
}

HUMAN_API const char* human_fall_reason_name(uint8_t reason) {
    return human_s3::fall_reason_name(static_cast<human_s3::FallReason>(reason));
}

HUMAN_API int human_tracker_step(void* raw_handle,
                                 const HumanCellInputC* cells,
                                 uint32_t count,
                                 float dt_sec,
                                 HumanStepResultC* out_result) {
    if (!raw_handle || !out_result || (count > 0 && !cells)) {
        return 0;
    }
    auto* handle = static_cast<NativeHumanHandle*>(raw_handle);
    std::memset(out_result, 0, sizeof(*out_result));
    handle->last_tracks.clear();

    auto& tracker = *handle->tracker;
    tracker.begin_frame();
    for (uint32_t i = 0; i < count; ++i) {
        const auto& c = cells[i];
        if (c.range_mm > 0) {
            tracker.set_cell_range_mm(c.cell, c.x, c.y, c.z, c.range_mm);
        } else {
            tracker.set_cell(c.cell, c.x, c.y, c.z);
        }
    }

    tracker.step(dt_sec, handle->last_result);
    const auto& res = handle->last_result;

    // Precompute per-slot world bounding boxes strictly from real measured matched cells
    float slot_wmin[human_s3::kMaxTracks][3];
    float slot_wmax[human_s3::kMaxTracks][3];
    int slot_meas_cnt[human_s3::kMaxTracks] = {};
    for (int s = 0; s < human_s3::kMaxTracks; ++s) {
        slot_wmin[s][0] = slot_wmin[s][1] = slot_wmin[s][2] = 1e9f;
        slot_wmax[s][0] = slot_wmax[s][1] = slot_wmax[s][2] = -1e9f;
    }
    for (int c = 0; c < human_s3::kCells; ++c) {
        if (handle->cur_range_mm[c] == 0) continue;
        const uint8_t f = handle->cell_flags[c];
        if ((f & human_s3::kCellFlagMeasuredMatch) == 0) continue;
        const int owner = static_cast<int>(f >> human_s3::kCellOwnerShift);
        if (owner < 1 || owner > human_s3::kMaxTracks) continue;
        const int s = owner - 1;
        float wx, wy, wz;
        handle->to_world(handle->points[c], wx, wy, wz);
        if (wx < slot_wmin[s][0]) slot_wmin[s][0] = wx;
        if (wy < slot_wmin[s][1]) slot_wmin[s][1] = wy;
        if (wz < slot_wmin[s][2]) slot_wmin[s][2] = wz;
        if (wx > slot_wmax[s][0]) slot_wmax[s][0] = wx;
        if (wy > slot_wmax[s][1]) slot_wmax[s][1] = wy;
        if (wz > slot_wmax[s][2]) slot_wmax[s][2] = wz;
        ++slot_meas_cnt[s];
    }

    int locked_count = 0;
    int tentative_count = 0;
    int fall_suspected_count = 0;
    for (int i = 0; i < res.track_count; ++i) {
        const auto& tr = res.tracks[i];
        if (tr.locked_human && tr.measured_this_frame) {
            ++locked_count;
            if (tr.fall_state == human_s3::FallState::kFallSuspected) {
                ++fall_suspected_count;
            }
        } else if (tr.measured_this_frame) {
            ++tentative_count;
        }

        HumanTrackC out{};
        out.track_id = tr.track_id;
        out.locked_human = tr.locked_human ? 1u : 0u;
        out.measured_this_frame = tr.measured_this_frame ? 1u : 0u;
        out.baseline_ready = tr.baseline_ready ? 1u : 0u;
        out.fall_state = static_cast<uint8_t>(tr.fall_state);
        out.fall_reason = static_cast<uint8_t>(tr.fall_reason);
        out.point_count = tr.point_count;
        out.box[0] = tr.box_c0;
        out.box[1] = tr.box_r0;
        out.box[2] = tr.box_c1;
        out.box[3] = tr.box_r1;
        out.xyz_m[0] = tr.center.x;
        out.xyz_m[1] = tr.center.y;
        out.xyz_m[2] = tr.center.z;
        out.range_m = tr.range_m;
        out.height_m = tr.height_m;
        out.h_p05 = tr.h_p05;
        out.h_p95 = tr.h_p95;
        out.horiz_m = tr.horiz_span_m;
        out.aspect = tr.aspect;
        out.drop_m = tr.drop_top_m;
        out.vel_mps = tr.vel_top_mps;
        out.acc_mps2 = tr.acc_top_mps2;
        out.peak_down_vel = tr.peak_down_vel_mps;
        out.peak_down_acc = tr.peak_down_acc_mps2;
        out.horiz_speed_mps = tr.horiz_speed_mps;
        out.low_sec = tr.low_posture_sec;
        out.still_sec = tr.still_sec;

        float wx = 0.0f, wy = 0.0f, wz = 0.0f;
        handle->to_world({tr.center.x, tr.center.y, tr.center.z}, wx, wy, wz);
        out.world_xyz_m[0] = wx;
        out.world_xyz_m[1] = wy;
        out.world_xyz_m[2] = wz;
        const int slot = tr.track_slot;
        if (tr.measured_this_frame && slot >= 0 && slot < human_s3::kMaxTracks && slot_meas_cnt[slot] > 0) {
            for (int k = 0; k < 3; ++k) {
                out.world_bbox_min[k] = slot_wmin[slot][k];
                out.world_bbox_max[k] = slot_wmax[slot][k];
            }
        } else {
            const float half_w = 0.5f * std::max(0.25f, tr.horiz_span_m);
            const float half_h = 0.5f * std::max(0.20f, tr.height_m);
            out.world_bbox_min[0] = wx - half_w;
            out.world_bbox_min[1] = wy - half_w;
            out.world_bbox_min[2] = wz - half_h;
            out.world_bbox_max[0] = wx + half_w;
            out.world_bbox_max[1] = wy + half_w;
            out.world_bbox_max[2] = wz + half_h;
        }
        handle->last_tracks.push_back(out);
    }

    out_result->ok = 1;
    out_result->frame_index = res.frame_index;
    out_result->valid_cells = res.valid_cells;
    out_result->fg_seed_cells = res.fg_seed_cells;
    out_result->candidate_count = res.candidate_count;
    out_result->locked_count = locked_count;
    out_result->tentative_count = tentative_count;
    out_result->fall_suspected_count = fall_suspected_count;
    out_result->total_tracks = static_cast<uint32_t>(handle->last_tracks.size());
    return 1;
}

HUMAN_API uint32_t human_tracker_copy_tracks(void* raw_handle,
                                             HumanTrackC* out_tracks,
                                             uint32_t max_tracks) {
    if (!raw_handle || !out_tracks || max_tracks == 0) {
        return 0;
    }
    const auto* handle = static_cast<const NativeHumanHandle*>(raw_handle);
    const uint32_t n = static_cast<uint32_t>(handle->last_tracks.size());
    const uint32_t copy_n = n < max_tracks ? n : max_tracks;
    if (copy_n > 0) {
        std::memcpy(out_tracks, handle->last_tracks.data(), copy_n * sizeof(HumanTrackC));
    }
    return copy_n;
}

HUMAN_API uint32_t human_tracker_extract_human_voxels(void* raw_handle,
                                                      float voxel_size_m,
                                                      uint32_t max_voxels_per_track,
                                                      HumanVoxelTrackHeaderC* out_headers,
                                                      uint32_t max_tracks,
                                                      int16_t* out_ijk,
                                                      uint32_t max_total_voxels,
                                                      uint32_t* out_track_count) {
    if (out_track_count) {
        *out_track_count = 0;
    }
    if (!raw_handle || !out_headers || !out_ijk || max_tracks == 0 || max_total_voxels == 0 ||
        !(voxel_size_m > 0.005f)) {
        return 0;
    }
    auto* handle = static_cast<NativeHumanHandle*>(raw_handle);
    const auto& res = handle->last_result;
    const float inv_v = 1.0f / voxel_size_m;

    uint32_t track_out_n = 0;
    uint32_t total_vox = 0;

    // Collect currently locked & measured tracks and extract strictly their real measured cells
    for (int i = 0; i < res.track_count && track_out_n < max_tracks; ++i) {
        const auto& tr = res.tracks[i];
        if (!tr.locked_human || !tr.measured_this_frame) continue;
        if (tr.track_slot < 0 || tr.track_slot >= human_s3::kMaxTracks) continue;

        const uint8_t target_owner = static_cast<uint8_t>(tr.track_slot + 1);
        handle->human_vox_set.clear();

        HumanVoxelTrackHeaderC hdr{};
        hdr.track_id = tr.track_id;
        hdr.voxel_offset = total_vox;
        hdr.voxel_count = 0;
        hdr.raw_point_count = 0;
        hdr.world_min[0] = hdr.world_min[1] = hdr.world_min[2] = 1e9f;
        hdr.world_max[0] = hdr.world_max[1] = hdr.world_max[2] = -1e9f;
        float sum_wx = 0.0f, sum_wy = 0.0f, sum_wz = 0.0f;

        const int r0 = std::max(0, tr.box_r0);
        const int r1 = std::min(human_s3::kHeight - 1, tr.box_r1);
        const int c0 = std::max(0, tr.box_c0);
        const int c1 = std::min(human_s3::kWidth - 1, tr.box_c1);

        // Collect unique body voxels across full head-to-toe span first, then uniformly
        // subsample only if count exceeds max_voxels_per_track (never truncates feet/legs).
        constexpr uint32_t kTrackGatherCap = 1024;
        int16_t tmp_ijk[kTrackGatherCap * 3];
        uint32_t gather_n = 0;

        for (int r = r0; r <= r1; ++r) {
            const int row_base = r << 8;
            for (int c = c0; c <= c1; ++c) {
                const int cell = row_base | c;
                if (handle->cur_range_mm[cell] == 0) continue;
                const uint8_t flags = handle->cell_flags[cell];
                if ((flags & human_s3::kCellFlagMeasuredMatch) == 0) continue;
                if ((flags >> human_s3::kCellOwnerShift) != target_owner) continue;

                float wx, wy, wz;
                handle->to_world(handle->points[cell], wx, wy, wz);
                sum_wx += wx;
                sum_wy += wy;
                sum_wz += wz;
                ++hdr.raw_point_count;
                if (wx < hdr.world_min[0]) hdr.world_min[0] = wx;
                if (wy < hdr.world_min[1]) hdr.world_min[1] = wy;
                if (wz < hdr.world_min[2]) hdr.world_min[2] = wz;
                if (wx > hdr.world_max[0]) hdr.world_max[0] = wx;
                if (wy > hdr.world_max[1]) hdr.world_max[1] = wy;
                if (wz > hdr.world_max[2]) hdr.world_max[2] = wz;

                if (gather_n >= kTrackGatherCap) {
                    continue;
                }
                const int qx = static_cast<int>(std::floor(wx * inv_v));
                const int qy = static_cast<int>(std::floor(wy * inv_v));
                const int qz = static_cast<int>(std::floor(wz * inv_v));
                if (qx < -32767 || qx > 32767 || qy < -32767 || qy > 32767 || qz < -32767 || qz > 32767) {
                    continue;
                }
                const int16_t ix = static_cast<int16_t>(qx);
                const int16_t iy = static_cast<int16_t>(qy);
                const int16_t iz = static_cast<int16_t>(qz);
                if (handle->human_vox_set.insert(pack_voxel_key(ix, iy, iz))) {
                    const size_t tbase = static_cast<size_t>(gather_n) * 3u;
                    tmp_ijk[tbase + 0] = ix;
                    tmp_ijk[tbase + 1] = iy;
                    tmp_ijk[tbase + 2] = iz;
                    ++gather_n;
                }
            }
        }

        const uint32_t room_left = total_vox < max_total_voxels ? (max_total_voxels - total_vox) : 0u;
        const uint32_t emit_n = std::min(gather_n, std::min(max_voxels_per_track, room_left));
        if (emit_n > 0) {
            if (emit_n == gather_n) {
                std::memcpy(out_ijk + static_cast<size_t>(total_vox) * 3u,
                            tmp_ijk,
                            static_cast<size_t>(emit_n) * 3u * sizeof(int16_t));
            } else {
                for (uint32_t k = 0; k < emit_n; ++k) {
                    const uint32_t src_idx = (k * gather_n) / emit_n;
                    const size_t dst = static_cast<size_t>(total_vox + k) * 3u;
                    const size_t src = static_cast<size_t>(src_idx) * 3u;
                    out_ijk[dst + 0] = tmp_ijk[src + 0];
                    out_ijk[dst + 1] = tmp_ijk[src + 1];
                    out_ijk[dst + 2] = tmp_ijk[src + 2];
                }
            }
            hdr.voxel_count = emit_n;
            total_vox += emit_n;
        }

        if (hdr.raw_point_count > 0) {
            const float inv_n = 1.0f / static_cast<float>(hdr.raw_point_count);
            hdr.world_center[0] = sum_wx * inv_n;
            hdr.world_center[1] = sum_wy * inv_n;
            hdr.world_center[2] = sum_wz * inv_n;
        } else {
            float wx, wy, wz;
            handle->to_world({tr.center.x, tr.center.y, tr.center.z}, wx, wy, wz);
            hdr.world_center[0] = hdr.world_min[0] = hdr.world_max[0] = wx;
            hdr.world_center[1] = hdr.world_min[1] = hdr.world_max[1] = wy;
            hdr.world_center[2] = hdr.world_min[2] = hdr.world_max[2] = wz;
        }
        out_headers[track_out_n++] = hdr;
    }

    if (out_track_count) {
        *out_track_count = track_out_n;
    }
    return total_vox;
}

HUMAN_API uint32_t human_tracker_extract_static_voxels(void* raw_handle,
                                                       float voxel_size_m,
                                                       float min_range_m,
                                                       float max_range_m,
                                                       float track_guard_margin_m,
                                                       int16_t* out_ijk,
                                                       uint32_t max_voxels) {
    if (!raw_handle || !out_ijk || max_voxels == 0 || !(voxel_size_m > 0.005f)) {
        return 0;
    }
    auto* handle = static_cast<NativeHumanHandle*>(raw_handle);
    const auto& res = handle->last_result;
    // Wait until frame_index >= 2 so bg_far_mm & prev_range_mm motion flags are active
    if (res.frame_index < 2) {
        return 0;
    }

    const uint16_t min_mm = static_cast<uint16_t>(std::max(100.0f, min_range_m * 1000.0f));
    const uint16_t max_mm = static_cast<uint16_t>(std::min(60000.0f, max_range_m * 1000.0f));
    const float inv_v = 1.0f / voxel_size_m;

    // Conservative 3D world guard cylinders around ALL active tracks (locked + tentative)
    // so moving people, elbows, bags or trailing edges never leak into the static env map.
    struct GuardCyl {
        float wx;
        float wy;
        float r2;
        float wz_min;
        float wz_max;
    };
    GuardCyl guards[human_s3::kMaxTracks];
    int guard_n = 0;
    for (int i = 0; i < res.track_count && guard_n < human_s3::kMaxTracks; ++i) {
        const auto& tr = res.tracks[i];
        float gwx, gwy, gwz;
        handle->to_world({tr.center.x, tr.center.y, tr.center.z}, gwx, gwy, gwz);
        const float r = std::max(track_guard_margin_m, 0.5f * tr.horiz_span_m + 0.35f);
        const float wz_lo = tr.h_p05 + handle->world_offset_m - 0.15f;
        const float wz_hi = tr.h_p95 + handle->world_offset_m + 0.35f;
        guards[guard_n++] = {gwx, gwy, r * r, std::max(0.14f, wz_lo), wz_hi};
    }

    handle->static_vox_set.clear();
    uint32_t out_n = 0;
    constexpr uint8_t kDynamicMask =
        human_s3::kCellFlagFgSeed | human_s3::kCellFlagMotion | human_s3::kCellFlagMeasuredMatch | 0xf0u;

    for (int c = 0; c < human_s3::kCells; ++c) {
        const uint16_t rmm = handle->cur_range_mm[c];
        if (rmm < min_mm || rmm > max_mm) continue;
        if ((handle->cell_flags[c] & kDynamicMask) != 0) continue;
        const uint16_t bg = handle->bg_far_mm[c];
        if (bg > 0 && rmm + 120 < bg) continue;

        float wx, wy, wz;
        handle->to_world(handle->points[c], wx, wy, wz);
        if (!std::isfinite(wx) || !std::isfinite(wy) || !std::isfinite(wz)) continue;

        bool guarded = false;
        for (int g = 0; g < guard_n; ++g) {
            if (wz >= guards[g].wz_min && wz <= guards[g].wz_max) {
                const float dx = wx - guards[g].wx;
                const float dy = wy - guards[g].wy;
                if (dx * dx + dy * dy <= guards[g].r2) {
                    guarded = true;
                    break;
                }
            }
        }
        if (guarded) continue;

        const int qx = static_cast<int>(std::floor(wx * inv_v));
        const int qy = static_cast<int>(std::floor(wy * inv_v));
        const int qz = static_cast<int>(std::floor(wz * inv_v));
        if (qx < -32767 || qx > 32767 || qy < -32767 || qy > 32767 || qz < -32767 || qz > 32767) {
            continue;
        }
        const int16_t ix = static_cast<int16_t>(qx);
        const int16_t iy = static_cast<int16_t>(qy);
        const int16_t iz = static_cast<int16_t>(qz);
        if (handle->static_vox_set.insert(pack_voxel_key(ix, iy, iz))) {
            if (out_n >= max_voxels) break;
            const size_t base = static_cast<size_t>(out_n) * 3u;
            out_ijk[base + 0] = ix;
            out_ijk[base + 1] = iy;
            out_ijk[base + 2] = iz;
            ++out_n;
        }
    }
    return out_n;
}

HUMAN_API uint32_t human_tracker_extract_static_points(void* raw_handle,
                                                       uint32_t max_points,
                                                       float* out_xyz) {
    if (!raw_handle || !out_xyz || max_points == 0) {
        return 0;
    }
    const auto* handle = static_cast<const NativeHumanHandle*>(raw_handle);
    constexpr uint8_t kDynamicMask =
        human_s3::kCellFlagFgSeed | human_s3::kCellFlagMotion | human_s3::kCellFlagMeasuredMatch | 0xf0u;

    uint32_t eligible = 0;
    for (int c = 0; c < human_s3::kCells; ++c) {
        const uint16_t rmm = handle->cur_range_mm[c];
        if (rmm < 450 || rmm > 7600) continue;
        if ((handle->cell_flags[c] & kDynamicMask) != 0) continue;
        ++eligible;
    }
    if (eligible == 0) return 0;

    const uint32_t stride = eligible > max_points ? (eligible / max_points) : 1u;
    uint32_t seen = 0;
    uint32_t out_n = 0;
    for (int c = 0; c < human_s3::kCells && out_n < max_points; ++c) {
        const uint16_t rmm = handle->cur_range_mm[c];
        if (rmm < 450 || rmm > 7600) continue;
        if ((handle->cell_flags[c] & kDynamicMask) != 0) continue;
        if ((seen++ % stride) != 0) continue;
        const auto& p = handle->points[c];
        const size_t base = static_cast<size_t>(out_n) * 3u;
        out_xyz[base + 0] = p.x;
        out_xyz[base + 1] = p.y;
        out_xyz[base + 2] = p.z;
        ++out_n;
    }
    return out_n;
}

namespace {

struct NativeGridHandle {
    static constexpr int32_t kCoarseBins = 512;

    int32_t lookup_low = 0;
    int32_t lookup_w = 0;
    double tolerance_deg = 0.02;
    float tan_tol_safe32 = 0.0f;
    std::vector<int32_t> lookup;
    // L2-cache-resident (192 * 512 * 2 B = 196 KB) diamond-angle LUT: s = y / (|x| + |y|) -> col hint
    std::vector<int16_t> coarse_lut;
    std::vector<float> cos_az32;
    std::vector<float> sin_az32;
    std::vector<float> cos_el32;
    std::vector<float> sin_el32;
    std::vector<double> az_flat;
    std::vector<double> el_flat;
    std::vector<double> keys;
    std::vector<int32_t> cells;

    // Pre-allocated O(1)-reset dedup buffers for 49152 cells
    std::vector<uint32_t> cell_gen;
    std::vector<uint32_t> cell_out_idx;
    std::vector<float> cell_best_r2;
    uint32_t cur_gen = 1;
};

struct GridEncodeStatsC {
    uint32_t valid_cells;
    uint32_t unknown_direction_points;
    uint32_t duplicate_points;
};

inline bool test_grid_cell_fast(int32_t cand,
                                float x,
                                float y,
                                float z,
                                const float* cos_az32,
                                const float* sin_az32,
                                const float* cos_el32,
                                const float* sin_el32,
                                float tan_safe) {
    const float caz = cos_az32[cand];
    const float saz = sin_az32[cand];
    const float dot_az = x * caz + y * saz;
    if (!(dot_az > 0.0f)) return false;
    const float cross_az = std::fabs(y * caz - x * saz);
    if (cross_az > dot_az * tan_safe) return false;

    // Only compute xy sqrt AFTER azimuth matches (avoids sqrt on misses)
    const float xy = std::sqrt(x * x + y * y);
    const float cel = cos_el32[cand];
    const float sel = sin_el32[cand];
    const float dot_el = xy * cel + z * sel;
    if (!(dot_el > 0.0f)) return false;
    const float cross_el = std::fabs(z * cel - xy * sel);
    return cross_el <= dot_el * tan_safe;
}

}  // namespace

HUMAN_API void* human_grid_create(const int32_t* lookup,
                                  int32_t lookup_low,
                                  int32_t lookup_w,
                                  const float* cos_az32,
                                  const float* sin_az32,
                                  const float* cos_el32,
                                  const float* sin_el32,
                                  const double* az_flat,
                                  const double* el_flat,
                                  const double* keys,
                                  const int32_t* cells,
                                  double tolerance_deg,
                                  float tan_tol_safe32) {
    if (!lookup || lookup_w <= 0 || !cos_az32 || !sin_az32 || !cos_el32 || !sin_el32 ||
        !az_flat || !el_flat || !keys || !cells) {
        return nullptr;
    }
    try {
        auto* g = new NativeGridHandle();
        g->lookup_low = lookup_low;
        g->lookup_w = lookup_w;
        g->tolerance_deg = tolerance_deg;
        g->tan_tol_safe32 = tan_tol_safe32;
        const size_t n_lookup = static_cast<size_t>(human_s3::kHeight) * static_cast<size_t>(lookup_w);
        g->lookup.assign(lookup, lookup + n_lookup);
        g->cos_az32.assign(cos_az32, cos_az32 + human_s3::kCells);
        g->sin_az32.assign(sin_az32, sin_az32 + human_s3::kCells);
        g->cos_el32.assign(cos_el32, cos_el32 + human_s3::kCells);
        g->sin_el32.assign(sin_el32, sin_el32 + human_s3::kCells);
        g->az_flat.assign(az_flat, az_flat + human_s3::kCells);
        g->el_flat.assign(el_flat, el_flat + human_s3::kCells);
        g->keys.assign(keys, keys + human_s3::kCells);
        g->cells.assign(cells, cells + human_s3::kCells);
        g->cell_gen.assign(human_s3::kCells, 0u);
        g->cell_out_idx.assign(human_s3::kCells, 0u);
        g->cell_best_r2.assign(human_s3::kCells, 0.0f);
        g->cur_gen = 1u;

        // Build L2-cache-resident (192 x 512) diamond-angle LUT for zero-atan2 fast lookup
        constexpr int32_t kBins = NativeGridHandle::kCoarseBins;
        g->coarse_lut.assign(static_cast<size_t>(human_s3::kHeight) * static_cast<size_t>(kBins), -1);
        for (int32_t r = 0; r < human_s3::kHeight; ++r) {
            int16_t* row_lut = g->coarse_lut.data() + static_cast<size_t>(r) * static_cast<size_t>(kBins);
            for (int32_t col = 0; col < human_s3::kWidth; ++col) {
                const int32_t cell_idx = (r << 8) | col;
                const float ca = g->cos_az32[cell_idx];
                const float sa = g->sin_az32[cell_idx];
                if (ca <= 0.0f) continue;
                const float s = sa / (ca + std::fabs(sa));  // in (-1, +1)
                const int32_t b = static_cast<int32_t>((s + 1.0f) * (0.5f * static_cast<float>(kBins - 1)) + 0.5f);
                for (int32_t db = -1; db <= 1; ++db) {
                    const int32_t bb = b + db;
                    if (bb >= 0 && bb < kBins && (db == 0 || row_lut[bb] < 0)) {
                        row_lut[bb] = static_cast<int16_t>(col);
                    }
                }
            }
        }
        return g;
    } catch (...) {
        return nullptr;
    }
}

HUMAN_API void human_grid_destroy(void* raw_grid) {
    delete static_cast<NativeGridHandle*>(raw_grid);
}

HUMAN_API uint32_t human_grid_encode_xyz_ring(void* raw_grid,
                                              const float* x_in,
                                              const float* y_in,
                                              const float* z_in,
                                              const uint16_t* ring_in,
                                              uint32_t n_points,
                                              HumanCellInputC* out_cells,
                                              uint32_t max_out,
                                              GridEncodeStatsC* out_stats) {
    if (!raw_grid || !out_cells || max_out == 0 || (n_points > 0 && (!x_in || !y_in || !z_in || !ring_in))) {
        return 0;
    }
    auto* g = static_cast<NativeGridHandle*>(raw_grid);
    ++g->cur_gen;
    if (g->cur_gen == 0u) {
        std::fill(g->cell_gen.begin(), g->cell_gen.end(), 0u);
        g->cur_gen = 1u;
    }
    const uint32_t gen = g->cur_gen;

    constexpr float kMinR2 = 0.35f * 0.35f;
    constexpr float kMaxR2 = 8.00f * 8.00f;
    constexpr double kRad2DegD = 57.2957795130823208768;
    constexpr int32_t kBins = NativeGridHandle::kCoarseBins;
    constexpr float kBinScale = 0.5f * static_cast<float>(kBins - 1);

    const int16_t* coarse_lut = g->coarse_lut.data();
    const float* cos_az32 = g->cos_az32.data();
    const float* sin_az32 = g->sin_az32.data();
    const float* cos_el32 = g->cos_el32.data();
    const float* sin_el32 = g->sin_el32.data();
    const float tan_safe = g->tan_tol_safe32;
    const double* keys = g->keys.data();
    const int32_t* key_cells = g->cells.data();
    const double* az_flat = g->az_flat.data();
    const double* el_flat = g->el_flat.data();
    const double tol_deg = g->tolerance_deg;

    uint32_t out_n = 0;
    uint32_t unknown_n = 0;
    uint32_t dup_n = 0;
    int32_t prev_col = -1;

    for (uint32_t i = 0; i < n_points; ++i) {
        const uint16_t ring = ring_in[i];
        if (ring >= human_s3::kHeight) continue;
        const float x = x_in[i];
        const float y = y_in[i];
        const float z = z_in[i];
        const float r2 = x * x + y * y + z * z;
        if (!std::isfinite(r2) || r2 < kMinR2 || r2 > kMaxR2) continue;

        const int32_t ring_base = static_cast<int32_t>(ring) << 8;
        int32_t cell = -1;

        // Fast predictor 1: consecutive IFW192S points share col or step by +/-1 (zero trig/LUT!)
        if (prev_col >= 0) {
            const int32_t c0 = ring_base | prev_col;
            if (test_grid_cell_fast(c0, x, y, z, cos_az32, sin_az32, cos_el32, sin_el32, tan_safe)) {
                cell = c0;
            } else if (prev_col > 0 &&
                       test_grid_cell_fast(c0 - 1, x, y, z, cos_az32, sin_az32, cos_el32, sin_el32, tan_safe)) {
                cell = c0 - 1;
            } else if (prev_col + 1 < human_s3::kWidth &&
                       test_grid_cell_fast(c0 + 1, x, y, z, cos_az32, sin_az32, cos_el32, sin_el32, tan_safe)) {
                cell = c0 + 1;
            }
        }

        // Fast predictor 2: L2-resident 196 KB diamond-angle LUT (zero atan2, 1 div!)
        if (cell < 0 && x > 0.0f) {
            const float s = y / (x + std::fabs(y));
            const int32_t bin = static_cast<int32_t>((s + 1.0f) * kBinScale + 0.5f);
            if (bin >= 0 && bin < kBins) {
                const int32_t hint = coarse_lut[static_cast<size_t>(ring) * static_cast<size_t>(kBins) + static_cast<size_t>(bin)];
                if (hint >= 0) {
                    const int32_t c_hint = ring_base | hint;
                    if (test_grid_cell_fast(c_hint, x, y, z, cos_az32, sin_az32, cos_el32, sin_el32, tan_safe)) {
                        cell = c_hint;
                    } else if (hint > 0 &&
                               test_grid_cell_fast(c_hint - 1, x, y, z, cos_az32, sin_az32, cos_el32, sin_el32, tan_safe)) {
                        cell = c_hint - 1;
                    } else if (hint + 1 < human_s3::kWidth &&
                               test_grid_cell_fast(c_hint + 1, x, y, z, cos_az32, sin_az32, cos_el32, sin_el32, tan_safe)) {
                        cell = c_hint + 1;
                    }
                }
            }
        }

        if (cell < 0) {
            // Exact float64 fallback matching pointcloud_grid.py
            const double x64 = static_cast<double>(x);
            const double y64 = static_cast<double>(y);
            const double z64 = static_cast<double>(z);
            const double az64 = std::atan2(y64, x64) * kRad2DegD;
            const double el64 = std::atan2(z64, std::hypot(x64, y64)) * kRad2DegD;
            const double query = az64 + 360.0 * static_cast<double>(ring);
            const double* it = std::lower_bound(keys, keys + human_s3::kCells, query);
            int idx_r = static_cast<int>(it - keys);
            if (idx_r >= human_s3::kCells) idx_r = human_s3::kCells - 1;
            const int idx_l = idx_r > 0 ? idx_r - 1 : 0;
            const int nearest = (std::fabs(keys[idx_l] - query) <= std::fabs(keys[idx_r] - query)) ? idx_l : idx_r;
            const int32_t cand = key_cells[nearest];
            if ((cand >> 8) == static_cast<int32_t>(ring) &&
                std::fabs(az_flat[cand] - az64) <= tol_deg &&
                std::fabs(el_flat[cand] - el64) <= tol_deg) {
                cell = cand;
            }
        }

        if (cell < 0) {
            ++unknown_n;
            continue;
        }
        prev_col = cell & 255;

        const uint16_t r_mm = static_cast<uint16_t>(
            std::max(1.0f, std::min(65535.0f, std::rintf(std::sqrt(r2) * 1000.0f))));

        if (g->cell_gen[cell] != gen) {
            if (out_n >= max_out) continue;
            g->cell_gen[cell] = gen;
            g->cell_out_idx[cell] = out_n;
            g->cell_best_r2[cell] = r2;
            out_cells[out_n] = {static_cast<uint16_t>(cell), r_mm, x, y, z};
            ++out_n;
        } else {
            ++dup_n;
            if (r2 < g->cell_best_r2[cell]) {
                g->cell_best_r2[cell] = r2;
                out_cells[g->cell_out_idx[cell]] = {static_cast<uint16_t>(cell), r_mm, x, y, z};
            }
        }
    }

    if (out_stats) {
        out_stats->valid_cells = out_n;
        out_stats->unknown_direction_points = unknown_n;
        out_stats->duplicate_points = dup_n;
    }
    return out_n;
}
