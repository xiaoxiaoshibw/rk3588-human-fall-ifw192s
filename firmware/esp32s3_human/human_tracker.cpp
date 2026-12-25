#include "human_tracker.hpp"

#include <algorithm>
#include <cmath>
#include <cstring>

namespace human_s3 {

namespace {

constexpr uint8_t kFlagFgSeed = kCellFlagFgSeed;
constexpr uint8_t kFlagVisited = 1u << 1;
constexpr uint8_t kFlagMotion = kCellFlagMotion;
constexpr uint8_t kFlagCandidate = kCellFlagMeasuredMatch;
// High nibble: previous owning track slot + 1, or current candidate index
// once that measured cell has been assigned by BFS.
constexpr int kOwnerShift = kCellOwnerShift;
constexpr uint8_t kOwnerMask = 0xf0;
constexpr int kShortMissFrames = 2;

constexpr float kPi = 3.14159265358979323846f;

inline float dot3(Vec3f a, Vec3f b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

inline float dot3_pt(Point3f a, Vec3f b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

inline Vec3f cross3(Vec3f a, Vec3f b) {
    return {
        a.y * b.z - a.z * b.y,
        a.z * b.x - a.x * b.z,
        a.x * b.y - a.y * b.x,
    };
}

inline Vec3f normalize3(Vec3f v) {
    const float n = std::sqrt(dot3(v, v));
    if (n < 1e-6f) {
        return {0.0f, 0.0f, 1.0f};
    }
    const float inv = 1.0f / n;
    return {v.x * inv, v.y * inv, v.z * inv};
}

inline int abs_diff_u16(uint16_t a, uint16_t b) {
    return a >= b ? static_cast<int>(a - b) : static_cast<int>(b - a);
}

// Closed-form Jacobi eigensolver for a 3x3 symmetric covariance matrix (zero heap).
// Returns smallest eigenvalue >= 0 and stores corresponding unit eigenvector in out_normal.
inline float min_eigen_sym3(float m00, float m01, float m02, float m11, float m12, float m22,
                            Vec3f& out_normal) {
    float a[3][3] = {
        {m00, m01, m02},
        {m01, m11, m12},
        {m02, m12, m22},
    };
    float v[3][3] = {
        {1.0f, 0.0f, 0.0f},
        {0.0f, 1.0f, 0.0f},
        {0.0f, 0.0f, 1.0f},
    };
    for (int iter = 0; iter < 15; ++iter) {
        int p = 0, q = 1;
        float max_off = std::fabs(a[0][1]);
        if (std::fabs(a[0][2]) > max_off) { max_off = std::fabs(a[0][2]); p = 0; q = 2; }
        if (std::fabs(a[1][2]) > max_off) { max_off = std::fabs(a[1][2]); p = 1; q = 2; }
        if (max_off < 1e-10f) break;

        const float apq = a[p][q];
        const float tau = (a[q][q] - a[p][p]) / (2.0f * apq);
        const float t = (tau >= 0.0f ? 1.0f : -1.0f) / (std::fabs(tau) + std::sqrt(1.0f + tau * tau));
        const float c = 1.0f / std::sqrt(1.0f + t * t);
        const float s = t * c;

        const float app = a[p][p];
        const float aqq = a[q][q];
        a[p][p] = app - t * apq;
        a[q][q] = aqq + t * apq;
        a[p][q] = 0.0f;
        a[q][p] = 0.0f;

        const int r = 3 - p - q;
        const float arp = a[r][p];
        const float arq = a[r][q];
        a[r][p] = a[p][r] = c * arp - s * arq;
        a[r][q] = a[q][r] = s * arp + c * arq;

        for (int k = 0; k < 3; ++k) {
            const float vkp = v[k][p];
            const float vkq = v[k][q];
            v[k][p] = c * vkp - s * vkq;
            v[k][q] = s * vkp + c * vkq;
        }
    }
    int min_idx = 0;
    if (a[1][1] < a[min_idx][min_idx]) min_idx = 1;
    if (a[2][2] < a[min_idx][min_idx]) min_idx = 2;
    out_normal = normalize3({v[0][min_idx], v[1][min_idx], v[2][min_idx]});
    return a[min_idx][min_idx] > 0.0f ? a[min_idx][min_idx] : 0.0f;
}

}  // namespace

Vec3f Config::gravity_up_from_pitch_roll(float pitch_deg, float roll_deg) {
    const float p = pitch_deg * (kPi / 180.0f);
    const float r = roll_deg * (kPi / 180.0f);
    // Sensor tilted downward by pitch_deg around +Y, roll_deg around +X.
    // World up in sensor frame: (-sin(p), -cos(p)*sin(r), cos(p)*cos(r)).
    const float cp = std::cos(p);
    return normalize3({-std::sin(p), -cp * std::sin(r), cp * std::cos(r)});
}

const char* fall_state_name(FallState state) {
    switch (state) {
        case FallState::kUpright: return "UPRIGHT";
        case FallState::kFalling: return "FALLING";
        case FallState::kFallSuspected: return "FALL_SUSPECTED";
        case FallState::kUnknown:
        default: return "UNKNOWN";
    }
}

const char* fall_reason_name(FallReason reason) {
    switch (reason) {
        case FallReason::kFastKinematic: return "FAST_KINEMATIC";
        case FallReason::kSlowDescent: return "SLOW_DESCENT";
        case FallReason::kNone:
        default: return "NONE";
    }
}

HumanTracker::HumanTracker(const Workspace& ws, const Config& cfg)
    : ws_(ws), cfg_(cfg) {
    g_up_ = normalize3(cfg_.gravity_up);
    rebuild_basis();
    reset();
}

void HumanTracker::set_gravity_up(Vec3f gravity_up) {
    const Vec3f new_g = normalize3(gravity_up);
    if (dot3(new_g, g_up_) > 1.0f - 1e-7f) {
        return;
    }
    const Vec3f old_g = g_up_;
    const Vec3f ref = (std::fabs(new_g.x) < 0.8f) ? Vec3f{1.0f, 0.0f, 0.0f}
                                                  : Vec3f{0.0f, 1.0f, 0.0f};
    const Vec3f new_v = normalize3(cross3(new_g, ref));
    const Vec3f new_u = normalize3(cross3(new_v, new_g));
    const Vec3f delta_g = {new_g.x - old_g.x, new_g.y - old_g.y, new_g.z - old_g.z};

    for (int t = 0; t < kMaxTracks; ++t) {
        Track& tr = tracks_[t];
        if (!tr.active) continue;
        const float dh = dot3(tr.center, delta_g);
        const float new_cu = dot3(tr.center, new_u);
        const float new_cv = dot3(tr.center, new_v);
        const float du = new_cu - tr.cu;
        const float dv = new_cv - tr.cv;
        tr.cu = new_cu;
        tr.cv = new_cv;
        tr.ch += dh;
        tr.start_cu += du;
        tr.start_cv += dv;
        tr.motion.origin.x += du;
        tr.motion.origin.y += dv;
        if (!tr.locked_human) {
            tr.motion.reset_vertical();
        }
        tr.h_p05 += dh;
        tr.h_p50 += dh;
        tr.h_p95 += dh;
        if (tr.baseline_ready) {
            tr.baseline_top_h += dh;
        }
        if (tr.filter_init) {
            tr.f_top_h += dh;
        }
        tr.renewal_top_h += dh;
    }
    g_up_ = new_g;
    u_axis_ = new_u;
    v_axis_ = new_v;
}

void HumanTracker::rebuild_basis() {
    // Choose a reference vector not parallel to g_up_
    const Vec3f ref = (std::fabs(g_up_.x) < 0.8f) ? Vec3f{1.0f, 0.0f, 0.0f}
                                                  : Vec3f{0.0f, 1.0f, 0.0f};
    v_axis_ = normalize3(cross3(g_up_, ref));
    u_axis_ = normalize3(cross3(v_axis_, g_up_));
}

void HumanTracker::reset() {
    frame_index_ = 0;
    next_track_id_ = 1;
    for (int t = 0; t < kMaxTracks; ++t) {
        tracks_[t] = Track{};
    }
    if (ws_.cur_range_mm) std::memset(ws_.cur_range_mm, 0, sizeof(uint16_t) * kCells);
    if (ws_.bg_far_mm) std::memset(ws_.bg_far_mm, 0, sizeof(uint16_t) * kCells);
    if (ws_.prev_range_mm) std::memset(ws_.prev_range_mm, 0, sizeof(uint16_t) * kCells);
    if (ws_.cell_flags) std::memset(ws_.cell_flags, 0, sizeof(uint8_t) * kCells);
}

void HumanTracker::begin_frame() {
    std::memset(ws_.cur_range_mm, 0, sizeof(uint16_t) * kCells);
}

void HumanTracker::set_cell(uint16_t cell, float x, float y, float z) {
    if (cell >= kCells) return;
    const float r2 = x * x + y * y + z * z;
    if (!(r2 > 0.01f)) return;
    const float r_mm_f = std::sqrt(r2) * 1000.0f;
    if (r_mm_f < static_cast<float>(cfg_.min_range_mm) ||
        r_mm_f > static_cast<float>(cfg_.max_range_mm)) {
        return;
    }
    const uint16_t r_mm = static_cast<uint16_t>(r_mm_f + 0.5f);
    set_cell_range_mm(cell, x, y, z, r_mm);
}

void HumanTracker::set_cell_range_mm(uint16_t cell, float x, float y, float z, uint16_t r_mm) {
    if (cell >= kCells) return;
    if (r_mm < cfg_.min_range_mm || r_mm > cfg_.max_range_mm) return;
    // Nearest-return tie-break if multiple returns hit same cell
    if (ws_.cur_range_mm[cell] == 0 || r_mm < ws_.cur_range_mm[cell]) {
        ws_.cur_range_mm[cell] = r_mm;
        ws_.points[cell] = {x, y, z};
    }
}

bool HumanTracker::finalize_candidate_slice(int q_begin, int q_end, int retain_slot,
                                            bool from_retain, int candidate_index,
                                            bool stamp_cells, Candidate& cand) {
    const int n = q_end - q_begin;
    if (n < cfg_.min_cluster_points) {
        return false;
    }

    float sum_x = 0.0f, sum_y = 0.0f, sum_z = 0.0f;
    float sum_u = 0.0f, sum_v = 0.0f, sum_h = 0.0f;
    float sum_r = 0.0f;
    float h_min = 1e9f, h_max = -1e9f;
    float u_min = 1e9f, u_max = -1e9f;
    float v_min = 1e9f, v_max = -1e9f;
    int r0 = kHeight, c0 = kWidth, r1 = -1, c1 = -1;
    int motion_points = 0;
    int owned_points = 0;

    for (int i = q_begin; i < q_end; ++i) {
        const uint16_t cur = ws_.bfs_queue[i];
        const int cr = cur >> 8;
        const int cc = cur & 255;
        const uint16_t cur_mm = ws_.cur_range_mm[cur];
        const Point3f pt = ws_.points[cur];
        const uint8_t cell_flags = ws_.cell_flags[cur];
        if (cell_flags & kFlagMotion) ++motion_points;
        if (retain_slot >= 0 && (cell_flags >> kOwnerShift) == retain_slot + 1) ++owned_points;

        const float pu = dot3_pt(pt, u_axis_);
        const float pv = dot3_pt(pt, v_axis_);
        const float ph = dot3_pt(pt, g_up_);

        sum_x += pt.x;
        sum_y += pt.y;
        sum_z += pt.z;
        sum_u += pu;
        sum_v += pv;
        sum_h += ph;
        sum_r += static_cast<float>(cur_mm) * 0.001f;

        if (ph < h_min) h_min = ph;
        if (ph > h_max) h_max = ph;
        if (pu < u_min) u_min = pu;
        if (pu > u_max) u_max = pu;
        if (pv < v_min) v_min = pv;
        if (pv > v_max) v_max = pv;
        if (cr < r0) r0 = cr;
        if (cr > r1) r1 = cr;
        if (cc < c0) c0 = cc;
        if (cc > c1) c1 = cc;
    }

    const float u_span = u_max - u_min;
    const float v_span = v_max - v_min;
    const float raw_h_span = h_max - h_min;
    if (u_span > cfg_.max_cluster_span_m || v_span > cfg_.max_cluster_span_m ||
        raw_h_span > cfg_.max_cluster_span_m) {
        return false;
    }

    // O(N) fixed-bin histogram for robust P05 / P25 / P50 / P75 / P95 height along gravity_up
    uint16_t hist[kHistBins];
    std::memset(hist, 0, sizeof(hist));
    constexpr float kBinSize = 0.02f;  // 2 cm
    constexpr float kInvBin = 1.0f / kBinSize;
    const float h_mid = 0.5f * (h_min + h_max);
    int motion_lower = 0;
    int motion_upper = 0;

    for (int i = q_begin; i < q_end; ++i) {
        const uint16_t cell = ws_.bfs_queue[i];
        const float ph = dot3_pt(ws_.points[cell], g_up_);
        if (ws_.cell_flags[cell] & kFlagMotion) {
            if (ph < h_mid) ++motion_lower;
            else ++motion_upper;
        }
        int b = static_cast<int>((ph - h_min) * kInvBin);
        if (b < 0) b = 0;
        if (b >= kHistBins) b = kHistBins - 1;
        hist[b]++;
    }

    const int target_05 = std::max(1, (n * 5) / 100);
    const int target_25 = std::max(1, (n * 25) / 100);
    const int target_50 = std::max(1, n / 2);
    const int target_75 = std::max(1, (n * 75) / 100);
    const int target_95 = std::max(1, (n * 95) / 100);
    int acc = 0;
    float hp05 = h_min, hp25 = h_min, hp50 = h_min, hp75 = h_max, hp95 = h_max;
    int b05 = 0, b95 = 0;
    bool got05 = false, got25 = false, got50 = false, got75 = false, got95 = false;
    for (int b = 0; b < kHistBins; ++b) {
        acc += hist[b];
        const float h_val = h_min + (static_cast<float>(b) + 0.5f) * kBinSize;
        if (!got05 && acc >= target_05) { hp05 = h_val; b05 = b; got05 = true; }
        if (!got25 && acc >= target_25) { hp25 = h_val; got25 = true; }
        if (!got50 && acc >= target_50) { hp50 = h_val; got50 = true; }
        if (!got75 && acc >= target_75) { hp75 = h_val; got75 = true; }
        if (!got95 && acc >= target_95) { hp95 = h_val; b95 = b; got95 = true; break; }
    }

    const int span_bins = std::max(1, b95 - b05 + 1);
    int filled_bins = 0;
    int cur_empty = 0;
    int max_empty = 0;
    int third_counts[3] = {0, 0, 0};
    int inner_points = 0;
    for (int b = b05; b <= b95; ++b) {
        const uint16_t cnt = hist[b];
        inner_points += cnt;
        int t_idx = ((b - b05) * 3) / span_bins;
        if (t_idx < 0) t_idx = 0;
        if (t_idx > 2) t_idx = 2;
        third_counts[t_idx] += cnt;

        const bool covered = (cnt > 0) ||
                             (b > b05 && hist[b - 1] > 0) ||
                             (b < b95 && hist[b + 1] > 0);
        if (covered) {
            ++filled_bins;
        }
        if (cnt == 0) {
            ++cur_empty;
            if (cur_empty > max_empty) max_empty = cur_empty;
        } else {
            cur_empty = 0;
        }
    }
    const int min_third = std::min(third_counts[0], std::min(third_counts[1], third_counts[2]));

    const float inv_n = 1.0f / static_cast<float>(n);
    cand = Candidate{};
    cand.point_count = n;
    cand.motion_points = motion_points;
    cand.motion_lower = motion_lower;
    cand.motion_upper = motion_upper;
    cand.owned_points = owned_points;
    cand.r0 = r0;
    cand.c0 = c0;
    cand.r1 = r1;
    cand.c1 = c1;
    cand.center = {sum_x * inv_n, sum_y * inv_n, sum_z * inv_n};
    cand.cu = sum_u * inv_n;
    cand.cv = sum_v * inv_n;
    cand.ch = sum_h * inv_n;
    cand.range_m = sum_r * inv_n;
    cand.h_p05 = hp05;
    cand.h_p50 = hp50;
    cand.h_p95 = hp95;
    cand.height_m = std::max(0.0f, hp95 - hp05);
    cand.iqr_height_m = std::max(0.0f, hp75 - hp25);
    cand.vertical_fill = static_cast<float>(filled_bins) / static_cast<float>(span_bins);
    cand.max_vertical_gap_m = static_cast<float>(max_empty) * kBinSize;
    cand.min_third_ratio =
        static_cast<float>(min_third) / static_cast<float>(std::max(1, inner_points));
    cand.horiz_span_m = std::max(u_span, v_span);
    cand.aspect = cand.height_m / std::max(cand.horiz_span_m, 0.15f);
    cand.plane_rms_m = 1.0f;
    cand.plane_inlier_25mm = 0.0f;
    if (cfg_.enable_planar_surface_veto &&
        n >= cfg_.human_min_lock_points &&
        cand.horiz_span_m >= cfg_.planar_veto_min_horiz_m) {
        float m00 = 0.0f, m01 = 0.0f, m02 = 0.0f;
        float m11 = 0.0f, m12 = 0.0f, m22 = 0.0f;
        for (int i = q_begin; i < q_end; ++i) {
            const Point3f& p = ws_.points[ws_.bfs_queue[i]];
            const float dx = p.x - cand.center.x;
            const float dy = p.y - cand.center.y;
            const float dz = p.z - cand.center.z;
            m00 += dx * dx;
            m01 += dx * dy;
            m02 += dx * dz;
            m11 += dy * dy;
            m12 += dy * dz;
            m22 += dz * dz;
        }
        Vec3f n_min{};
        const float l0 = min_eigen_sym3(m00 * inv_n, m01 * inv_n, m02 * inv_n,
                                        m11 * inv_n, m12 * inv_n, m22 * inv_n, n_min);
        cand.plane_rms_m = std::sqrt(l0);
        if (cand.plane_rms_m <= cfg_.planar_veto_max_rms_m) {
            int inliers = 0;
            for (int i = q_begin; i < q_end; ++i) {
                const Point3f& p = ws_.points[ws_.bfs_queue[i]];
                const float d = (p.x - cand.center.x) * n_min.x +
                                (p.y - cand.center.y) * n_min.y +
                                (p.z - cand.center.z) * n_min.z;
                if (std::fabs(d) <= 0.025f) ++inliers;
            }
            cand.plane_inlier_25mm = static_cast<float>(inliers) * inv_n;
        }
    }
    cand.from_retain = from_retain;
    cand.retain_track_slot = retain_slot;

    if (stamp_cells && candidate_index >= 0 && candidate_index < kMaxCandidates) {
        for (int i = q_begin; i < q_end; ++i) {
            uint8_t& flags = ws_.cell_flags[ws_.bfs_queue[i]];
            flags = static_cast<uint8_t>((flags & ~kOwnerMask) | kFlagCandidate |
                                         (candidate_index << kOwnerShift));
        }
    }
    return true;
}

int HumanTracker::grow_cluster_and_split(uint16_t seed_cell, int retain_slot,
                                         uint16_t ref_mm, float dt,
                                         Candidate* out_cands, int cand_count) {
    static constexpr int dr[8] = {-1, -1, -1, 0, 0, 1, 1, 1};
    static constexpr int dc[8] = {-1, 0, 1, -1, 1, -1, 0, 1};

    const Point3f seed_pt = ws_.points[seed_cell];
    const float seed_u = dot3_pt(seed_pt, u_axis_);
    const float seed_v = dot3_pt(seed_pt, v_axis_);

    int box_r0 = 0, box_c0 = 0, box_r1 = kHeight - 1, box_c1 = kWidth - 1;
    const bool retain_mode = retain_slot >= 0;
    bool has_nearby_peer = false;
    if (retain_mode) {
        const Track& tr = tracks_[retain_slot];
        const int row_pad = tr.locked_human &&
            (tr.drop_top_m >= 0.30f || std::fabs(tr.f_top_v) >= 0.35f) ? 24 : 16;
        box_r0 = std::max(0, tr.box_r0 - row_pad);
        box_c0 = std::max(0, tr.box_c0 - 16);
        box_r1 = std::min(kHeight - 1, tr.box_r1 + row_pad);
        box_c1 = std::min(kWidth - 1, tr.box_c1 + 16);
        if (cfg_.enable_multi_person_split) {
            for (int t = 0; t < kMaxTracks; ++t) {
                if (t == retain_slot || !tracks_[t].active) continue;
                const Track& peer = tracks_[t];
                if (!peer.locked_human && peer.age_frames < 2) continue;
                const float du_p = peer.cu - tr.cu;
                const float dv_p = peer.cv - tr.cv;
                if (du_p * du_p + dv_p * dv_p <= 1.50f * 1.50f &&
                    std::fabs(peer.range_m - tr.range_m) <= 0.80f) {
                    has_nearby_peer = true;
                    box_r0 = std::min(box_r0, std::max(0, peer.box_r0 - 16));
                    box_c0 = std::min(box_c0, std::max(0, peer.box_c0 - 16));
                    box_r1 = std::max(box_r1, std::min(kHeight - 1, peer.box_r1 + 16));
                    box_c1 = std::max(box_c1, std::min(kWidth - 1, peer.box_c1 + 16));
                }
            }
        }
    }
    const float max_horiz_r = has_nearby_peer ? 1.85f : 1.15f;
    const float max_horiz_r2 = max_horiz_r * max_horiz_r;

    int head = 0;
    int tail = 0;
    ws_.bfs_queue[tail++] = seed_cell;
    ws_.cell_flags[seed_cell] |= kFlagVisited;

    float h_min = 1e9f, h_max = -1e9f;
    float u_min = 1e9f, u_max = -1e9f;
    float v_min = 1e9f, v_max = -1e9f;
    float sum_u = 0.0f, sum_v = 0.0f, sum_r = 0.0f;

    while (head < tail) {
        const uint16_t cur = ws_.bfs_queue[head++];
        const int cr = cur >> 8;
        const int cc = cur & 255;
        const uint16_t cur_mm = ws_.cur_range_mm[cur];
        const Point3f pt = ws_.points[cur];

        const float pu = dot3_pt(pt, u_axis_);
        const float pv = dot3_pt(pt, v_axis_);
        const float ph = dot3_pt(pt, g_up_);
        sum_u += pu;
        sum_v += pv;
        sum_r += static_cast<float>(cur_mm) * 0.001f;
        if (ph < h_min) h_min = ph;
        if (ph > h_max) h_max = ph;
        if (pu < u_min) u_min = pu;
        if (pu > u_max) u_max = pu;
        if (pv < v_min) v_min = pv;
        if (pv > v_max) v_max = pv;

        for (int k = 0; k < 8; ++k) {
            const int nr = cr + dr[k];
            const int nc = cc + dc[k];
            if (nr < box_r0 || nr > box_r1 || nc < box_c0 || nc > box_c1) continue;
            const uint16_t nb = static_cast<uint16_t>((nr << 8) | nc);
            if (ws_.cell_flags[nb] & kFlagVisited) continue;
            const uint16_t nb_mm = ws_.cur_range_mm[nb];
            if (nb_mm == 0) continue;

            // Depth continuity gate
            if (abs_diff_u16(nb_mm, cur_mm) > cfg_.bfs_step_mm) continue;

            // Prevent bleeding into static background wall/floor
            const uint16_t bg_mm = ws_.bg_far_mm[nb];
            const bool is_fg = (ws_.cell_flags[nb] & kFlagFgSeed) != 0;
            const uint8_t prev_owner = ws_.cell_flags[nb] >> kOwnerShift;
            const bool was_owned = (retain_mode && prev_owner == retain_slot + 1) ||
                                   (has_nearby_peer && prev_owner > 0 && prev_owner <= kMaxTracks &&
                                    tracks_[prev_owner - 1].active && tracks_[prev_owner - 1].locked_human);
            if (!is_fg) {
                const bool tight_retain_body =
                    retain_mode && was_owned && (abs_diff_u16(nb_mm, ref_mm) <= 300);
                if (!tight_retain_body && bg_mm > 0 && nb_mm + 140 >= bg_mm) {
                    continue;
                }
            }

            if (retain_mode && abs_diff_u16(nb_mm, ref_mm) > cfg_.retain_margin_mm + 350) {
                continue;
            }

            // Physical horizontal radius cap around seed to avoid creeping across floor
            const Point3f npt = ws_.points[nb];
            const float du = dot3_pt(npt, u_axis_) - seed_u;
            const float dv = dot3_pt(npt, v_axis_) - seed_v;
            if (du * du + dv * dv > max_horiz_r2) continue;

            ws_.cell_flags[nb] |= kFlagVisited;
            if (tail < kCells) {
                ws_.bfs_queue[tail++] = nb;
            }
        }
    }

    if (tail < cfg_.min_cluster_points) {
        return cand_count;
    }

    const float u_span = u_max - u_min;
    const float v_span = v_max - v_min;
    const float raw_h_span = h_max - h_min;
    const float max_pre_split_span = cfg_.enable_multi_person_split
        ? std::max(cfg_.max_cluster_span_m, 2.80f)
        : cfg_.max_cluster_span_m;
    if (u_span > max_pre_split_span || v_span > max_pre_split_span ||
        raw_h_span > cfg_.max_cluster_span_m) {
        return cand_count;
    }

    // Multi-person anti-adhesion split 1: Track-guided partition when >= 2 active tracks
    // project inside the same merged BFS component (prevents side-by-side swallowing).
    if (cfg_.enable_multi_person_split && cand_count + 1 < kMaxCandidates &&
        tail >= 2 * cfg_.min_cluster_points) {
        const float mean_r = sum_r / static_cast<float>(tail);
        int guide_slots[kMaxTracks];
        float guide_u[kMaxTracks];
        float guide_v[kMaxTracks];
        float guide_r[kMaxTracks];
        int guide_n = 0;

        for (int pass = 0; pass < 2; ++pass) {
            const bool want_locked = (pass == 0);
            for (int t = 0; t < kMaxTracks; ++t) {
                const Track& tr = tracks_[t];
                if (!tr.active || tr.locked_human != want_locked) continue;
                if (!tr.locked_human && (tr.age_frames < 1 || tr.horiz_span_m > cfg_.human_max_horiz_m)) {
                    continue;
                }
                const float horizon = dt + tr.missed_sec;
                const float pu = tr.cu + tr.vel_u * horizon;
                const float pv = tr.cv + tr.vel_v * horizon;
                if (pu < u_min - 0.32f || pu > u_max + 0.32f ||
                    pv < v_min - 0.32f || pv > v_max + 0.32f) {
                    continue;
                }
                if (std::fabs(tr.range_m - mean_r) > 0.85f) continue;
                if (tr.h_p50 < h_min - 0.45f || tr.h_p50 > h_max + 0.45f) continue;
                bool dup = false;
                for (int g = 0; g < guide_n; ++g) {
                    const float dgu = pu - guide_u[g];
                    const float dgv = pv - guide_v[g];
                    if (dgu * dgu + dgv * dgv < cfg_.split_guided_min_sep_m * cfg_.split_guided_min_sep_m) {
                        dup = true;
                        break;
                    }
                }
                if (!dup && guide_n < 6) {
                    guide_slots[guide_n] = t;
                    guide_u[guide_n] = pu;
                    guide_v[guide_n] = pv;
                    guide_r[guide_n] = tr.range_m;
                    ++guide_n;
                }
            }
        }

        if (guide_n >= 2) {
            int slice_begin[6];
            int slice_end[6];
            int valid_slices = 0;

            if (guide_n == 2) {
                // Refine cut line between the two predicted centers via 1D density valley
                const float ax_u = guide_u[1] - guide_u[0];
                const float ax_v = guide_v[1] - guide_v[0];
                const float ax_len = std::sqrt(ax_u * ax_u + ax_v * ax_v);
                const float eu = ax_u / std::max(ax_len, 1e-4f);
                const float ev = ax_v / std::max(ax_len, 1e-4f);
                const float p0 = guide_u[0] * eu + guide_v[0] * ev;
                const float p1 = guide_u[1] * eu + guide_v[1] * ev;
                constexpr int kCutBins = 24;
                int c_hist[kCutBins] = {};
                const float inv_span = static_cast<float>(kCutBins) / std::max(p1 - p0, 1e-3f);
                for (int i = 0; i < tail; ++i) {
                    const Point3f& pt = ws_.points[ws_.bfs_queue[i]];
                    const float proj = dot3_pt(pt, u_axis_) * eu + dot3_pt(pt, v_axis_) * ev;
                    const int b = static_cast<int>((proj - p0) * inv_span);
                    if (b >= 0 && b < kCutBins) c_hist[b]++;
                }
                int best_b = kCutBins / 2;
                int best_cnt = c_hist[best_b];
                for (int b = kCutBins / 4; b <= (3 * kCutBins) / 4; ++b) {
                    const int sm = c_hist[b] + (b > 0 ? c_hist[b - 1] : 0) +
                                   (b + 1 < kCutBins ? c_hist[b + 1] : 0);
                    const int cur_best_sm = best_cnt + (best_b > 0 ? c_hist[best_b - 1] : 0) +
                                            (best_b + 1 < kCutBins ? c_hist[best_b + 1] : 0);
                    if (sm < cur_best_sm) {
                        best_b = b;
                        best_cnt = c_hist[b];
                    }
                }
                const float cut_proj = p0 + (static_cast<float>(best_b) + 0.5f) / inv_span;
                uint16_t* mid = std::partition(
                    ws_.bfs_queue, ws_.bfs_queue + tail,
                    [&](uint16_t cell) {
                        const Point3f& pt = ws_.points[cell];
                        const float proj = dot3_pt(pt, u_axis_) * eu + dot3_pt(pt, v_axis_) * ev;
                        return proj <= cut_proj;
                    });
                const int mid_idx = static_cast<int>(mid - ws_.bfs_queue);
                slice_begin[0] = 0;
                slice_end[0] = mid_idx;
                slice_begin[1] = mid_idx;
                slice_end[1] = tail;
            } else {
                // K-way in-place partition by nearest predicted track anchor
                int cursor = 0;
                for (int g = 0; g < guide_n; ++g) {
                    slice_begin[g] = cursor;
                    if (g == guide_n - 1) {
                        slice_end[g] = tail;
                        cursor = tail;
                    } else {
                        uint16_t* part_end = std::partition(
                            ws_.bfs_queue + cursor, ws_.bfs_queue + tail,
                            [&](uint16_t cell) {
                                const Point3f& pt = ws_.points[cell];
                                const float pu = dot3_pt(pt, u_axis_);
                                const float pv = dot3_pt(pt, v_axis_);
                                const float rm = static_cast<float>(ws_.cur_range_mm[cell]) * 0.001f;
                                int best_g = g;
                                float best_d = 1e9f;
                                for (int k = g; k < guide_n; ++k) {
                                    const float du = pu - guide_u[k];
                                    const float dv = pv - guide_v[k];
                                    const float dr_m = rm - guide_r[k];
                                    const float d = du * du + dv * dv + 0.20f * dr_m * dr_m;
                                    if (d < best_d) {
                                        best_d = d;
                                        best_g = k;
                                    }
                                }
                                return best_g == g;
                            });
                        cursor = static_cast<int>(part_end - ws_.bfs_queue);
                        slice_end[g] = cursor;
                    }
                }
            }

            for (int g = 0; g < guide_n; ++g) {
                if (slice_end[g] - slice_begin[g] >= cfg_.min_cluster_points) {
                    ++valid_slices;
                }
            }
            if (valid_slices >= 2) {
                int emitted = 0;
                for (int g = 0; g < guide_n && cand_count < kMaxCandidates; ++g) {
                    Candidate sub{};
                    const int g_slot = guide_slots[g];
                    const bool sub_retain = retain_mode && (g_slot == retain_slot || tracks_[g_slot].locked_human);
                    if (finalize_candidate_slice(slice_begin[g], slice_end[g], g_slot, sub_retain,
                                                 cand_count, true, sub)) {
                        out_cands[cand_count++] = sub;
                        ++emitted;
                    }
                }
                if (emitted >= 1) {
                    return cand_count;
                }
            }
        }
    }

    // Multi-person anti-adhesion split 2: Unsupervised horizontal principal-axis peak-valley split
    // for tall wide clusters (e.g. 2-3 upright people entering side-by-side before locking).
    if (cfg_.enable_multi_person_split && cand_count + 1 < kMaxCandidates &&
        tail >= 2 * cfg_.min_cluster_points && raw_h_span >= 0.90f &&
        std::max(u_span, v_span) >= cfg_.split_min_horiz_span_m * 0.85f) {
        const float inv_n = 1.0f / static_cast<float>(tail);
        const float mean_u = sum_u * inv_n;
        const float mean_v = sum_v * inv_n;
        float cuu = 0.0f, cuv = 0.0f, cvv = 0.0f;
        for (int i = 0; i < tail; ++i) {
            const Point3f& pt = ws_.points[ws_.bfs_queue[i]];
            const float du = dot3_pt(pt, u_axis_) - mean_u;
            const float dv = dot3_pt(pt, v_axis_) - mean_v;
            cuu += du * du;
            cuv += du * dv;
            cvv += dv * dv;
        }
        // Closed-form 2x2 principal eigenvector
        const float diff = cuu - cvv;
        const float angle = 0.5f * std::atan2(2.0f * cuv, diff);
        const float eu = std::cos(angle);
        const float ev = std::sin(angle);

        float p_min = 1e9f, p_max = -1e9f;
        for (int i = 0; i < tail; ++i) {
            const Point3f& pt = ws_.points[ws_.bfs_queue[i]];
            const float proj = (dot3_pt(pt, u_axis_) - mean_u) * eu +
                               (dot3_pt(pt, v_axis_) - mean_v) * ev;
            if (proj < p_min) p_min = proj;
            if (proj > p_max) p_max = proj;
        }
        const float major_span = p_max - p_min;
        if (major_span >= cfg_.split_min_horiz_span_m) {
            constexpr float kAxisBin = 0.04f;
            constexpr int kMaxAxisBins = 72;
            const int n_bins = std::min(kMaxAxisBins, std::max(8, static_cast<int>(major_span / kAxisBin) + 1));
            int bin_tot[kMaxAxisBins] = {};
            int bin_up[kMaxAxisBins] = {};
            const float upper_h_thresh = h_min + 0.55f * raw_h_span;
            for (int i = 0; i < tail; ++i) {
                const Point3f& pt = ws_.points[ws_.bfs_queue[i]];
                const float proj = (dot3_pt(pt, u_axis_) - mean_u) * eu +
                                   (dot3_pt(pt, v_axis_) - mean_v) * ev;
                int b = static_cast<int>((proj - p_min) / kAxisBin);
                if (b < 0) b = 0;
                if (b >= n_bins) b = n_bins - 1;
                bin_tot[b]++;
                if (dot3_pt(pt, g_up_) >= upper_h_thresh) {
                    bin_up[b]++;
                }
            }
            int sm_tot[kMaxAxisBins] = {};
            int sm_up[kMaxAxisBins] = {};
            for (int b = 0; b < n_bins; ++b) {
                sm_tot[b] = 2 * bin_tot[b] + (b > 0 ? bin_tot[b - 1] : 0) +
                            (b + 1 < n_bins ? bin_tot[b + 1] : 0);
                sm_up[b] = 2 * bin_up[b] + (b > 0 ? bin_up[b - 1] : 0) +
                           (b + 1 < n_bins ? bin_up[b + 1] : 0);
            }

            const int min_sep_bins = std::max(6, static_cast<int>(cfg_.split_min_peak_sep_m / kAxisBin + 0.5f));
            int prefix_tot[kMaxAxisBins + 1] = {};
            for (int b = 0; b < n_bins; ++b) {
                prefix_tot[b + 1] = prefix_tot[b] + bin_tot[b];
            }
            int best_valley = -1;
            float best_score = 0.0f;
            for (int v = 3; v < n_bins - 3; ++v) {
                const int left_cnt = prefix_tot[v + 1];
                const int right_cnt = tail - left_cnt;
                if (left_cnt < cfg_.min_cluster_points || right_cnt < cfg_.min_cluster_points) {
                    continue;
                }
                int lp = 0;
                for (int b = 1; b <= v - 2; ++b) {
                    if (sm_tot[b] > sm_tot[lp]) lp = b;
                }
                int rp = v + 2;
                for (int b = v + 2; b < n_bins; ++b) {
                    if (sm_tot[b] > sm_tot[rp]) rp = b;
                }
                if (rp - lp < min_sep_bins) continue;
                const int min_peak_tot = std::min(sm_tot[lp], sm_tot[rp]);
                const int min_peak_up = std::min(sm_up[lp], sm_up[rp]);
                if (min_peak_tot < 24 || min_peak_up < 10) continue;

                const float tot_ratio = static_cast<float>(sm_tot[v]) / static_cast<float>(min_peak_tot);
                const float up_ratio = static_cast<float>(sm_up[v]) / static_cast<float>(min_peak_up);
                if (tot_ratio <= 0.58f || up_ratio <= 0.35f) {
                    const float balance = static_cast<float>(std::min(left_cnt, right_cnt)) /
                                          static_cast<float>(std::max(left_cnt, right_cnt));
                    const float score = (1.0f - std::min(tot_ratio, up_ratio)) *
                                        static_cast<float>(min_peak_tot) * (0.5f + 0.5f * balance);
                    if (score > best_score) {
                        best_score = score;
                        best_valley = v;
                    }
                }
            }

            if (best_valley >= 0) {
                const float cut_val = p_min + (static_cast<float>(best_valley) + 0.5f) * kAxisBin;
                uint16_t* mid = std::partition(
                    ws_.bfs_queue, ws_.bfs_queue + tail,
                    [&](uint16_t cell) {
                        const Point3f& pt = ws_.points[cell];
                        const float proj = (dot3_pt(pt, u_axis_) - mean_u) * eu +
                                           (dot3_pt(pt, v_axis_) - mean_v) * ev;
                        return proj <= cut_val;
                    });
                const int mid_idx = static_cast<int>(mid - ws_.bfs_queue);
                Candidate left_c{}, right_c{};
                const bool left_ok = finalize_candidate_slice(0, mid_idx, -1, false, -1, false, left_c);
                const bool right_ok = finalize_candidate_slice(mid_idx, tail, -1, false, -1, false, right_c);
                const bool both_human_like =
                    left_ok && right_ok &&
                    left_c.height_m >= 0.85f && right_c.height_m >= 0.85f &&
                    left_c.horiz_span_m >= cfg_.human_min_horiz_m &&
                    right_c.horiz_span_m >= cfg_.human_min_horiz_m;
                if (both_human_like) {
                    if (finalize_candidate_slice(0, mid_idx, retain_slot, retain_mode,
                                                 cand_count, true, left_c)) {
                        out_cands[cand_count++] = left_c;
                    }
                    if (cand_count < kMaxCandidates &&
                        finalize_candidate_slice(mid_idx, tail, -1, false,
                                                 cand_count, true, right_c)) {
                        out_cands[cand_count++] = right_c;
                    }
                    return cand_count;
                }
            }
        }
    }

    // Standard single unsplit cluster
    Candidate single{};
    if (finalize_candidate_slice(0, tail, retain_slot, retain_mode, cand_count, true, single)) {
        out_cands[cand_count++] = single;
    }
    return cand_count;
}

bool HumanTracker::upright_geometry(const Candidate& cand) const {
    const bool high_edge = (cand.r0 <= 1 || cand.r1 >= kHeight - 2) && cand.h_p05 > 0.0f;
    if (high_edge || cand.r0 > cfg_.human_max_bottom_row) return false;
    if (cand.height_m < cfg_.human_min_upright_h_m ||
        cand.height_m > cfg_.human_max_upright_h_m ||
        cand.horiz_span_m > cfg_.human_max_horiz_m || cand.aspect < 1.05f) {
        return false;
    }
    if (cand.horiz_span_m >= 0.25f && cand.point_count < cfg_.human_min_lock_points) {
        return false;
    }
    if (cand.vertical_fill < cfg_.human_min_vertical_fill ||
        cand.max_vertical_gap_m > cfg_.human_max_vertical_gap_m ||
        cand.iqr_height_m < cfg_.human_min_iqr_ratio * cand.height_m ||
        cand.min_third_ratio < cfg_.human_min_third_ratio) {
        return false;
    }
    if (cfg_.enable_planar_surface_veto &&
        cand.horiz_span_m >= cfg_.planar_veto_min_horiz_m &&
        cand.plane_rms_m <= cfg_.planar_veto_max_rms_m &&
        cand.plane_inlier_25mm >= cfg_.planar_veto_min_inlier_25mm) {
        return false;
    }
    return true;
}

float HumanTracker::association_distance_squared(const Track& tr, const Candidate& cand,
                                                 float dt) const {
    const float horizon = dt + tr.missed_sec;
    const float du = cand.cu - (tr.cu + tr.vel_u * horizon);
    const float dv = cand.cv - (tr.cv + tr.vel_v * horizon);
    const float dh = cand.ch - tr.ch;
    const float horizontal_sq = du * du + dv * dv;
    const float horizontal_limit = std::min(cfg_.assoc_horiz_m, 0.22f + cfg_.human_max_speed_mps * horizon);
    if (horizontal_sq > horizontal_limit * horizontal_limit) return INFINITY;

    bool postural_match = false;
    if (tr.locked_human) {
        const bool columns_overlap = cand.c0 <= tr.box_c1 && tr.box_c0 <= cand.c1;
        const bool rising = cand.h_p95 >= tr.h_p95 + 0.12f;
        const bool low_track = tr.drop_top_m >= 0.35f || tr.fall_state == FallState::kFalling ||
                               tr.fall_state == FallState::kFallSuspected;
        postural_match = low_track && columns_overlap && horizontal_sq <= 0.45f * 0.45f &&
                         std::fabs(cand.range_m - tr.range_m) <= 0.65f;
        const bool covers_body = cand.height_m >= 0.60f && cand.horiz_span_m >= cfg_.human_min_horiz_m;
        const bool covers_low_body = tr.baseline_ready && cand.height_m >= cfg_.collapsed_min_height_m &&
                                     cand.horiz_span_m >= 0.50f &&
                                     cand.h_p95 <= tr.baseline_top_h - 0.45f &&
                                     cand.h_p05 <= tr.h_p05 + (postural_match && rising ? 0.50f : 0.30f);
        const bool covers_rising_body = postural_match && rising && cand.height_m >= 0.42f &&
                                        cand.horiz_span_m >= 0.28f && cand.h_p95 <= tr.baseline_top_h + 0.20f;
        if (!covers_body && !covers_low_body && !covers_rising_body) return INFINITY;
        // A sudden loss of the bottom half without downward motion is usually a split.
        if (cand.h_p05 > tr.h_p05 + 0.42f && cand.height_m < 0.72f * tr.height_m &&
            cand.h_p95 > tr.h_p95 - 0.22f && !covers_rising_body) return INFINITY;
    } else if (!upright_geometry(cand)) {
        return INFINITY;
    }

    const float distance_sq = horizontal_sq + (postural_match ? 0.25f : 1.0f) * dh * dh;
    const float limit_3d = std::min(cfg_.assoc_3d_m, 0.32f + 4.0f * horizon);
    return distance_sq <= limit_3d * limit_3d ? distance_sq : INFINITY;
}

void HumanTracker::associate_group_optimal(bool locked_group, const Candidate* candidates,
                                           int cand_count, float dt, uint8_t* cand_slots) {
    int row_slots[kMaxTracks];
    int n_rows = 0;
    for (int t = 0; t < kMaxTracks; ++t) {
        const Track& tr = tracks_[t];
        if (tr.active && !tr.measured_this_frame && tr.locked_human == locked_group) {
            row_slots[n_rows++] = t;
        }
    }
    if (n_rows == 0) return;

    int col_cands[kMaxCandidates];
    int n_real_cols = 0;
    for (int i = 0; i < cand_count; ++i) {
        if (!cand_slots[i]) {
            col_cands[n_real_cols++] = i;
        }
    }
    if (n_real_cols == 0) return;

    // Exact small-N Kuhn-Munkres (Hungarian) optimal bipartite matching with dummy unmatched
    // columns (zero heap allocation). Maximizes valid matches first, then minimizes total cost.
    constexpr int kMaxCols = kMaxCandidates + kMaxTracks;
    constexpr float kUnmatchedCost = 50.0f;
    const int n_cols = n_real_cols + n_rows;

    float cost[kMaxTracks + 1][kMaxCols + 1];
    for (int i = 1; i <= n_rows; ++i) {
        const int t_slot = row_slots[i - 1];
        const Track& tr = tracks_[t_slot];
        for (int j = 1; j <= n_real_cols; ++j) {
            const int c_idx = col_cands[j - 1];
            const Candidate& cand = candidates[c_idx];
            const float d2 = association_distance_squared(tr, cand, dt);
            if (!std::isfinite(d2)) {
                cost[i][j] = kUnmatchedCost;
            } else {
                float cval = 0.05f + d2;
                if (tr.locked_human && tr.baseline_ready && upright_geometry(cand)) {
                    const float dh_base = cand.height_m - tr.baseline_height;
                    cval += 0.12f * dh_base * dh_base;
                }
                if (cand.from_retain && cand.retain_track_slot == t_slot) {
                    cval -= 0.02f;
                }
                cost[i][j] = cval;
            }
        }
        for (int j = n_real_cols + 1; j <= n_cols; ++j) {
            cost[i][j] = kUnmatchedCost;
        }
    }

    float u[kMaxTracks + 1] = {};
    float v[kMaxCols + 1] = {};
    int p[kMaxCols + 1] = {};
    int way[kMaxCols + 1] = {};

    for (int i = 1; i <= n_rows; ++i) {
        p[0] = i;
        int j0 = 0;
        float minv[kMaxCols + 1];
        bool used[kMaxCols + 1] = {};
        for (int j = 0; j <= n_cols; ++j) {
            minv[j] = 1e9f;
            way[j] = 0;
        }
        do {
            used[j0] = true;
            const int i0 = p[j0];
            float delta = 1e9f;
            int j1 = 0;
            for (int j = 1; j <= n_cols; ++j) {
                if (used[j]) continue;
                const float cur = cost[i0][j] - u[i0] - v[j];
                if (cur < minv[j]) {
                    minv[j] = cur;
                    way[j] = j0;
                }
                if (minv[j] < delta) {
                    delta = minv[j];
                    j1 = j;
                }
            }
            for (int j = 0; j <= n_cols; ++j) {
                if (used[j]) {
                    u[p[j]] += delta;
                    v[j] -= delta;
                } else {
                    minv[j] -= delta;
                }
            }
            j0 = j1;
        } while (p[j0] != 0);

        do {
            const int j1 = way[j0];
            p[j0] = p[j1];
            j0 = j1;
        } while (j0 != 0);
    }

    int row_assign[kMaxTracks + 1] = {};
    for (int j = 1; j <= n_cols; ++j) {
        if (p[j] > 0 && p[j] <= n_rows) {
            row_assign[p[j]] = j;
        }
    }

    for (int i = 1; i <= n_rows; ++i) {
        const int col = row_assign[i];
        if (col >= 1 && col <= n_real_cols && cost[i][col] < kUnmatchedCost * 0.5f) {
            const int t_slot = row_slots[i - 1];
            const int c_idx = col_cands[col - 1];
            update_track_from_candidate(tracks_[t_slot], candidates[c_idx], dt);
            cand_slots[c_idx] = static_cast<uint8_t>(t_slot + 1);
        }
    }
}

void HumanTracker::update_track_from_candidate(Track& tr, const Candidate& cand,
                                               float dt) {
    const bool continuous = tr.age_frames > 0 && tr.miss_frames == 0;
    const float elapsed = dt + tr.missed_sec;
    const bool upright = upright_geometry(cand);
    const float du_step = cand.cu - tr.cu;
    const float dv_step = cand.cv - tr.cv;
    const float step_m = continuous ? std::sqrt(du_step * du_step + dv_step * dv_step) : 0.0f;
    const Vec3f position = {cand.cu, cand.cv, 0.0f};
    MotionWindow& motion = tr.motion;
    bool moving = false;
    MotionWindow saved_vert{};
    const bool has_saved_vert =
        cfg_.enable_vertical_articulation_lock && !tr.locked_human && motion.vert_active;
    if (has_saved_vert) {
        saved_vert = motion;
    }
    if (!upright || !continuous || motion.seconds + dt > cfg_.motion_window_sec ||
        step_m > cfg_.human_max_speed_mps * dt || std::fabs(cand.height_m - tr.height_m) > 0.26f) {
        motion = MotionWindow{position};
        tr.upright_frames = 0;
        if (has_saved_vert && upright && continuous && saved_vert.vert_sec + dt <= 2.2f) {
            motion.vert_active = true;
            motion.vert_sec = saved_vert.vert_sec;
            motion.vert_frames = saved_vert.vert_frames;
            motion.vert_origin_u = saved_vert.vert_origin_u;
            motion.vert_origin_v = saved_vert.vert_origin_v;
            motion.vert_min_h95 = saved_vert.vert_min_h95;
            motion.vert_max_h95 = saved_vert.vert_max_h95;
            motion.vert_min_h = saved_vert.vert_min_h;
            motion.vert_max_h = saved_vert.vert_max_h;
            motion.vert_min_h05 = saved_vert.vert_min_h05;
            motion.vert_max_h05 = saved_vert.vert_max_h05;
            motion.vert_dual_depth = saved_vert.vert_dual_depth;
        }
    } else if (tr.upright_frames > 0) {
        motion.seconds += dt;
        motion.path_m += step_m;
        if (step_m >= 0.012f) ++motion.moving_steps;
        const float range_step = std::fabs(cand.range_m - tr.range_m);
        const bool radial_motion = range_step >= std::max(0.025f, 0.70f * step_m) &&
                                   std::fabs(cand.height_m - tr.height_m) <= 0.10f &&
                                   std::fabs(cand.h_p05 - tr.h_p05) <= 0.12f &&
                                   std::fabs(cand.h_p95 - tr.h_p95) <= 0.12f &&
                                   std::abs(cand.point_count - tr.point_count) <= tr.point_count / 6;
        const bool dual_half_motion = tr.locked_human ||
                                      (cand.motion_lower >= 2 && cand.motion_upper >= 2);
        if (radial_motion ||
            (dual_half_motion && cand.motion_points >= std::max(4, cand.point_count / 100))) {
            ++motion.depth_frames;
        }
        const Vec3f net = {position.x - motion.origin.x, position.y - motion.origin.y, 0.0f};
        const float displacement = std::sqrt(dot3(net, net));
        const float min_displacement = tr.locked_human ? 0.075f : cfg_.motion_lock_disp_m;
        moving = motion.moving_steps >= 2 && motion.depth_frames >= 2 &&
                 displacement >= min_displacement && displacement >= 0.60f * motion.path_m;
    }

    bool vert_locked_now = false;
    if (cfg_.enable_vertical_articulation_lock && !tr.locked_human) {
        const bool dual_now = cand.motion_lower >= 2 && cand.motion_upper >= 2 &&
                              cand.motion_points >= std::max(4, cand.point_count / 100);
        if (!upright || !continuous || !motion.vert_active || motion.vert_sec + dt > 2.2f) {
            if (upright) {
                motion.vert_active = true;
                motion.vert_sec = 0.0f;
                motion.vert_frames = 1;
                motion.vert_origin_u = cand.cu;
                motion.vert_origin_v = cand.cv;
                motion.vert_min_h95 = motion.vert_max_h95 = cand.h_p95;
                motion.vert_min_h = motion.vert_max_h = cand.height_m;
                motion.vert_min_h05 = motion.vert_max_h05 = cand.h_p05;
                motion.vert_dual_depth = dual_now ? 1 : 0;
            } else {
                motion.reset_vertical();
            }
        } else {
            motion.vert_sec += dt;
            motion.vert_frames += 1;
            if (cand.h_p95 < motion.vert_min_h95) motion.vert_min_h95 = cand.h_p95;
            if (cand.h_p95 > motion.vert_max_h95) motion.vert_max_h95 = cand.h_p95;
            if (cand.height_m < motion.vert_min_h) motion.vert_min_h = cand.height_m;
            if (cand.height_m > motion.vert_max_h) motion.vert_max_h = cand.height_m;
            if (cand.h_p05 < motion.vert_min_h05) motion.vert_min_h05 = cand.h_p05;
            if (cand.h_p05 > motion.vert_max_h05) motion.vert_max_h05 = cand.h_p05;
            if (dual_now) motion.vert_dual_depth += 1;

            const float h95_exc = motion.vert_max_h95 - motion.vert_min_h95;
            const float h_exc = motion.vert_max_h - motion.vert_min_h;
            const float bot_drift = motion.vert_max_h05 - motion.vert_min_h05;
            const float vdu = cand.cu - motion.vert_origin_u;
            const float vdv = cand.cv - motion.vert_origin_v;
            const float v_hdisp = std::sqrt(vdu * vdu + vdv * vdv);

            if (motion.vert_dual_depth >= 2 && motion.vert_sec <= 2.2f && h95_exc >= 0.08f) {
                tr.still_sec = std::min(tr.still_sec, cfg_.motion_window_sec * 0.5f);
            }
            if (motion.vert_frames >= cfg_.lock_min_frames &&
                cand.point_count >= cfg_.human_min_lock_points &&
                cand.horiz_span_m >= cfg_.human_min_horiz_m &&
                motion.vert_dual_depth >= 4 &&
                h95_exc >= 0.18f && h_exc >= 0.14f &&
                bot_drift <= 0.18f && v_hdisp <= 0.35f) {
                motion = MotionWindow{position};
                tr.locked_human = true;
                tr.still_sec = 0.0f;
                tr.renewal_top_h = cand.h_p95;
                tr.fall_state = FallState::kUpright;
                tr.fall_reason = FallReason::kNone;
                tr.low_posture_sec = 0.0f;
                vert_locked_now = true;
            }
        }
    }

    if (upright) {
        if (tr.upright_frames < cfg_.lock_min_frames) ++tr.upright_frames;
        if (!vert_locked_now && moving && tr.upright_frames >= cfg_.lock_min_frames &&
            cand.horiz_span_m >= cfg_.human_min_horiz_m &&
            (tr.locked_human || cand.point_count >= cfg_.human_min_lock_points)) {
            motion = MotionWindow{position};
            if (!tr.locked_human) {
                tr.locked_human = true;
                tr.fall_state = FallState::kUpright;
            }
            tr.still_sec = 0.0f;
            tr.renewal_top_h = cand.h_p95;
        }
    }

    if (tr.age_frames == 0) {
        tr.start_cu = cand.cu;
        tr.start_cv = cand.cv;
        tr.vel_u = 0.0f;
        tr.vel_v = 0.0f;
    } else if (continuous) {
        const float raw_vu = (cand.cu - tr.cu) / dt;
        const float raw_vv = (cand.cv - tr.cv) / dt;
        tr.vel_u = 0.65f * tr.vel_u + 0.35f * raw_vu;
        tr.vel_v = 0.65f * tr.vel_v + 0.35f * raw_vv;
    }

    tr.measured_this_frame = true;
    tr.miss_frames = 0;
    tr.missed_sec = 0.0f;
    tr.age_frames += 1;
    tr.point_count = cand.point_count;
    tr.box_r0 = cand.r0;
    tr.box_c0 = cand.c0;
    tr.box_r1 = cand.r1;
    tr.box_c1 = cand.c1;
    tr.center = cand.center;
    tr.cu = cand.cu;
    tr.cv = cand.cv;
    tr.ch = cand.ch;
    tr.range_m = cand.range_m;
    tr.h_p05 = cand.h_p05;
    tr.h_p50 = cand.h_p50;
    tr.h_p95 = cand.h_p95;
    tr.height_m = cand.height_m;
    tr.horiz_span_m = cand.horiz_span_m;
    tr.aspect = cand.aspect;

    // Learn the baseline from qualified upright observations of this track.
    if (upright && tr.fall_state != FallState::kFalling &&
        tr.fall_state != FallState::kFallSuspected) {
        if (!tr.baseline_ready) {
            tr.baseline_top_h = cand.h_p95;
            tr.baseline_height = cand.height_m;
            tr.baseline_ready = true;
        } else {
            // Slow EMA upward/steady tracking; do not pull baseline down during descent
            const float alpha = (cand.h_p95 >= tr.baseline_top_h - 0.10f) ? 0.12f : 0.02f;
            tr.baseline_top_h = (1.0f - alpha) * tr.baseline_top_h + alpha * cand.h_p95;
            tr.baseline_height = (1.0f - alpha) * tr.baseline_height + alpha * cand.height_m;
        }
    }

    if (vert_locked_now) {
        // Never backfill pre-admission vertical descent as fall evidence
        tr.hist_count = 0;
        tr.hist_head = 0;
        tr.peak_down_vel = 0.0f;
        tr.peak_down_acc = 0.0f;
        tr.peak_brake_acc = 0.0f;
        tr.low_posture_sec = 0.0f;
        tr.fall_reason = FallReason::kNone;
        tr.fall_state = FallState::kUpright;
        tr.baseline_top_h = tr.baseline_ready ? std::max(tr.baseline_top_h, cand.h_p95) : cand.h_p95;
        tr.baseline_height = tr.baseline_ready ? std::max(tr.baseline_height, cand.height_m) : cand.height_m;
        tr.baseline_ready = true;
    } else {
        update_kinematics_and_fall(tr, elapsed, continuous ? dt : 0.0f);
    }
    // Sustained, measured vertical motion can renew an established lock during a bend or rise.
    if (tr.locked_human && continuous && std::fabs(tr.f_top_h - tr.renewal_top_h) >= 0.20f &&
        std::fabs(tr.h_p95 - tr.f_top_h) <= 0.10f && cand.horiz_span_m >= 0.28f) {
        tr.still_sec = 0.0f;
        tr.renewal_top_h = tr.f_top_h;
    }
}

void HumanTracker::update_kinematics_and_fall(Track& tr, float dt, float observed_dt) {
    // Alpha-beta-gamma filter on h_p95 for noise-tolerant 10 Hz velocity & acceleration
    if (!tr.filter_init) {
        tr.f_top_h = tr.h_p95;
        tr.f_top_v = 0.0f;
        tr.f_top_a = 0.0f;
        tr.filter_init = true;
    } else {
        const float h_pred = tr.f_top_h + tr.f_top_v * dt + 0.5f * tr.f_top_a * dt * dt;
        const float v_pred = tr.f_top_v + tr.f_top_a * dt;
        const float resid = tr.h_p95 - h_pred;

        constexpr float kAlpha = 0.52f;
        constexpr float kBeta = 0.22f;
        constexpr float kGamma = 0.045f;

        tr.f_top_h = h_pred + kAlpha * resid;
        tr.f_top_v = v_pred + (kBeta / dt) * resid;
        tr.f_top_a = tr.f_top_a + (2.0f * kGamma / (dt * dt)) * resid;

        // Clamp non-physical outliers from single-frame occlusion
        tr.f_top_v = std::max(-6.0f, std::min(6.0f, tr.f_top_v));
        tr.f_top_a = std::max(-25.0f, std::min(25.0f, tr.f_top_a));
    }

    tr.drop_top_m = tr.baseline_ready ? std::max(0.0f, tr.baseline_top_h - tr.h_p95) : 0.0f;

    // Push into sliding kinematic window
    KinSample sample{};
    sample.dt = dt;
    sample.down_vel = std::max(0.0f, -tr.f_top_v);
    sample.down_acc = std::max(0.0f, -tr.f_top_a);
    sample.brake_acc = std::max(0.0f, tr.f_top_a);
    sample.drop_top = tr.drop_top_m;

    tr.history[tr.hist_head] = sample;
    tr.hist_head = (tr.hist_head + 1) % kKinematicWindow;
    if (tr.hist_count < kKinematicWindow) tr.hist_count += 1;

    float peak_dv = 0.0f;
    float peak_da = 0.0f;
    float peak_ba = 0.0f;
    float peak_drop = 0.0f;
    for (int i = 0; i < tr.hist_count; ++i) {
        const KinSample& s = tr.history[i];
        if (s.down_vel > peak_dv) peak_dv = s.down_vel;
        if (s.down_acc > peak_da) peak_da = s.down_acc;
        if (s.brake_acc > peak_ba) peak_ba = s.brake_acc;
        if (s.drop_top > peak_drop) peak_drop = s.drop_top;
    }
    tr.peak_down_vel = peak_dv;
    tr.peak_down_acc = peak_da;
    tr.peak_brake_acc = peak_ba;

    if (!tr.locked_human || !tr.baseline_ready) {
        tr.low_posture_sec = 0.0f;
        return;
    }

    const bool is_collapsed =
        ((tr.height_m <= cfg_.collapsed_height_m && tr.aspect <= cfg_.collapsed_aspect_max) ||
         (tr.height_m <= cfg_.very_low_height_m));

    const bool fast_kin =
        (peak_dv >= cfg_.fast_down_vel_mps &&
         (peak_da >= cfg_.fast_acc_mps2 || peak_ba >= cfg_.fast_acc_mps2) &&
         tr.drop_top_m >= cfg_.fast_drop_m);

    const bool slow_kin =
        (peak_dv >= cfg_.slow_down_vel_mps && tr.drop_top_m >= cfg_.slow_drop_m);

    // Upright recovery clears fall state (filters bending / picking up items)
    if (tr.height_m >= cfg_.recover_height_m && tr.drop_top_m <= cfg_.recover_drop_m) {
        tr.fall_state = FallState::kUpright;
        tr.fall_reason = FallReason::kNone;
        tr.low_posture_sec = 0.0f;
        return;
    }

    // Intermediate rising poses do not clear an existing suspicion.
    if (tr.fall_state == FallState::kFallSuspected) {
        if (is_collapsed) tr.low_posture_sec += observed_dt;
        return;
    }

    if (is_collapsed && (fast_kin || slow_kin || tr.low_posture_sec > 0.0f)) {
        tr.low_posture_sec += observed_dt;
        if (tr.fall_reason == FallReason::kNone) {
            tr.fall_reason = fast_kin ? FallReason::kFastKinematic : FallReason::kSlowDescent;
        }
        if (tr.low_posture_sec >= cfg_.fall_hold_sec) {
            tr.fall_state = FallState::kFallSuspected;
        } else {
            tr.fall_state = FallState::kFalling;
        }
    } else {
        tr.low_posture_sec = 0.0f;
        tr.fall_reason = FallReason::kNone;
        tr.fall_state = (fast_kin || slow_kin ||
                         (tr.drop_top_m >= 0.45f && tr.f_top_v <= -0.35f))
                            ? FallState::kFalling : FallState::kUpright;
    }
}

void HumanTracker::update_background(const uint8_t* candidate_owners) {
    const Track* locked[kMaxTracks];
    int locked_count = 0;
    for (const Track& tr : tracks_) {
        if (tr.active && tr.locked_human && tr.miss_frames <= kShortMissFrames && tr.missed_sec <= 0.35f) {
            locked[locked_count++] = &tr;
        }
    }
    for (int c = 0; c < kCells; ++c) {
        const uint16_t cur = ws_.cur_range_mm[c];
        const uint8_t flags = ws_.cell_flags[c];
        const bool was_fg = (flags & kFlagFgSeed) != 0;
        const bool was_motion = (flags & kFlagMotion) != 0;
        const uint8_t index = flags >> kOwnerShift;
        const bool matched_now = (flags & kFlagCandidate) != 0 && cur > 0 && candidate_owners[index] != 0;
        uint8_t owner = (flags & kFlagCandidate) ? candidate_owners[index] : 0;
        if (!(flags & kFlagCandidate) && index != 0 && index <= kMaxTracks) {
            const Track& prior = tracks_[index - 1];
            if (prior.active && prior.locked_human && prior.miss_frames > 0 &&
                prior.miss_frames <= kShortMissFrames && prior.missed_sec <= 0.35f &&
                (cur == 0 || std::fabs(cur - 1000.0f * prior.range_m) <= 300.0f)) {
                owner = index;
            }
        }
        uint8_t out_flags = static_cast<uint8_t>(owner << kOwnerShift);
        if (was_fg) out_flags |= kFlagFgSeed;
        if (was_motion) out_flags |= kFlagMotion;
        if (matched_now) out_flags |= kFlagCandidate;
        ws_.cell_flags[c] = out_flags;
        const uint16_t prev = ws_.prev_range_mm[c];
        ws_.prev_range_mm[c] = cur;
        if (cur == 0) continue;

        if (owner == 0) {
            const uint16_t bg = ws_.bg_far_mm[c];
            // Keep nearby edges of the locked return from becoming background.
            if (locked_count && (bg == 0 || cur < bg) && prev > 0 && abs_diff_u16(cur, prev) <= 150) {
                const int row = c >> 8;
                const int col = c & 255;
                bool protect = false;
                for (int i = 0; i < locked_count; ++i) {
                    const Track& tr = *locked[i];
                    if (row >= tr.box_r0 - 1 && row <= tr.box_r1 + 1 &&
                        col >= tr.box_c0 - 1 && col <= tr.box_c1 + 1 &&
                        std::fabs(cur - 1000.0f * tr.range_m) <= 300.0f) {
                        protect = true;
                        break;
                    }
                }
                if (protect) continue;
            }
            if (bg == 0) {
                // Only initialize previously missing bg cell once it is stable across frames
                if (prev > 0 && abs_diff_u16(cur, prev) <= 100) {
                    ws_.bg_far_mm[c] = cur;
                }
            } else if (cur > bg + 150) {
                // Person walked away exposing farther static wall/floor -> adopt quickly
                ws_.bg_far_mm[c] = cur;
            } else if (abs_diff_u16(cur, bg) <= 150) {
                // Slow smoothing on stable static surface
                const int blended = (static_cast<int>(bg) * 15 + static_cast<int>(cur)) >> 4;
                ws_.bg_far_mm[c] = static_cast<uint16_t>(blended);
            } else if (prev > 0 && abs_diff_u16(cur, prev) <= 35 && cur < bg) {
                // A stable closer return can become background after the owner is gone.
                ws_.bg_far_mm[c] = static_cast<uint16_t>(bg - std::max(1, (bg - cur) >> 5));
            }
        }
    }
}

void HumanTracker::step(float dt_sec, FrameResult& out) {
    const bool gap = !std::isfinite(dt_sec) || dt_sec <= 0.0f || dt_sec > 0.35f;
    const float dt = gap ? 0.104f : std::max(0.04f, dt_sec);
    out = FrameResult{};
    out.frame_index = frame_index_;

    // Break continuity before consuming any old spatial or kinematic support.
    bool retain_owner[kMaxTracks + 1] = {};
    for (int t = 0; t < kMaxTracks; ++t) {
        Track& tr = tracks_[t];
        if (!tr.active) continue;
        tr.still_sec += dt;
        if (tr.fall_state == FallState::kFallSuspected) tr.suspected_sec += dt;
        else tr.suspected_sec = 0.0f;
        const float hold = tr.locked_human ? cfg_.still_hold_sec : cfg_.motion_window_sec;
        const bool expired = tr.fall_state == FallState::kFallSuspected
                                 ? tr.suspected_sec >= cfg_.suspected_hold_sec : tr.still_sec >= hold;
        if (gap || expired) tr.active = false;
        retain_owner[t + 1] = tr.active;
    }
    if (gap) std::memset(ws_.prev_range_mm, 0, sizeof(uint16_t) * kCells);

    int valid_cells = 0;
    int fg_seeds = 0;
    for (int c = 0; c < kCells; ++c) {
        const uint8_t raw_flags = ws_.cell_flags[c];
        const uint8_t owner = raw_flags >> kOwnerShift;
        uint8_t flags = (owner <= kMaxTracks && retain_owner[owner]) ? (raw_flags & kOwnerMask) : 0;
        const uint16_t cur = ws_.cur_range_mm[c];
        if (cur > 0) {
            valid_cells++;
            if (frame_index_ > 0) {
                const uint16_t bg = ws_.bg_far_mm[c];
                const uint16_t prev = ws_.prev_range_mm[c];
                const bool closer_than_bg = (bg > 0 && cur + cfg_.fg_margin_mm < bg);
                const bool closer_than_prev = (prev > 0 && cur + cfg_.fg_margin_mm < prev);
                if (prev > 0 && abs_diff_u16(cur, prev) >= cfg_.motion_depth_mm) flags |= kFlagMotion;
                if (closer_than_bg || closer_than_prev) {
                    flags |= kFlagFgSeed;
                    fg_seeds++;
                }
            }
        }
        ws_.cell_flags[c] = flags;
    }

    out.valid_cells = valid_cells;
    out.fg_seed_cells = fg_seeds;

    // Frame 0: bootstrap far-bg & prev directly without requiring empty room
    if (frame_index_ == 0) {
        for (int c = 0; c < kCells; ++c) {
            ws_.bg_far_mm[c] = ws_.cur_range_mm[c];
            ws_.prev_range_mm[c] = ws_.cur_range_mm[c];
        }
        frame_index_++;
        return;
    }

    Candidate candidates[kMaxCandidates];
    int cand_count = 0;

    // Stage 1: Segment inside a track's own recent measured coverage.
    for (int t = 0; t < kMaxTracks; ++t) {
        Track& tr = tracks_[t];
        if (!tr.active) continue;
        tr.measured_this_frame = false;

        const uint16_t pred_mm = static_cast<uint16_t>(
            std::max(100.0f, std::min(60000.0f, tr.range_m * 1000.0f)));
        const int row_pad = tr.locked_human &&
            (tr.drop_top_m >= 0.30f || std::fabs(tr.f_top_v) >= 0.35f) ? 24 : 12;
        const int r0 = std::max(0, tr.box_r0 - row_pad);
        const int c0 = std::max(0, tr.box_c0 - 12);
        const int r1 = std::min(kHeight - 1, tr.box_r1 + row_pad);
        const int c1 = std::min(kWidth - 1, tr.box_c1 + 12);

        // Pick best seed inside predicted region (prefer previously owned or fg_seed near pred_mm)
        int best_seed = -1;
        int best_score = 1000000;
        for (int r = r0; r <= r1; ++r) {
            for (int c = c0; c <= c1; ++c) {
                const uint16_t cell = static_cast<uint16_t>((r << 8) | c);
                if (ws_.cell_flags[cell] & kFlagVisited) continue;
                const uint16_t mm = ws_.cur_range_mm[cell];
                if (mm == 0) continue;
                const int dmm = abs_diff_u16(mm, pred_mm);
                if (dmm > cfg_.retain_margin_mm) continue;
                const bool is_fg = (ws_.cell_flags[cell] & kFlagFgSeed) != 0;
                const bool was_owned = (ws_.cell_flags[cell] >> kOwnerShift) == t + 1;
                if (!is_fg && !was_owned) continue;
                const int score = dmm - (is_fg ? 250 : 0) - (was_owned ? 120 : 0);
                if (score < best_score) {
                    best_score = score;
                    best_seed = cell;
                }
            }
        }

        if (best_seed >= 0 && cand_count < kMaxCandidates) {
            cand_count = grow_cluster_and_split(static_cast<uint16_t>(best_seed), t, pred_mm, dt,
                                                candidates, cand_count);
        }
    }

    // Stage 2: Discover new moving / foreground objects across full grid (stride-2 coarse seed scan)
    for (int r = 0; r < kHeight; r += 2) {
        for (int c = 0; c < kWidth; c += 2) {
            if (cand_count >= kMaxCandidates) break;
            const uint16_t cell = static_cast<uint16_t>((r << 8) | c);
            const uint8_t f = ws_.cell_flags[cell];
            if ((f & kFlagFgSeed) == 0 || (f & kFlagVisited) != 0) continue;
            cand_count = grow_cluster_and_split(cell, -1, ws_.cur_range_mm[cell], dt,
                                                candidates, cand_count);
        }
    }

    out.candidate_count = cand_count;

    // Stage 3: Global optimal bipartite association (locked tracks first, then tentative tracks)
    uint8_t cand_slots[kMaxCandidates] = {};
    associate_group_optimal(true, candidates, cand_count, dt, cand_slots);
    associate_group_optimal(false, candidates, cand_count, dt, cand_slots);

    // 3c. Age out unmeasured tracks (never fabricate measured points)
    for (int t = 0; t < kMaxTracks; ++t) {
        Track& tr = tracks_[t];
        if (!tr.active || tr.measured_this_frame) continue;
        tr.miss_frames += 1;
        tr.missed_sec += dt;
        if (tr.locked_human && tr.miss_frames <= kShortMissFrames && tr.missed_sec <= 0.35f) continue;
        tr.vel_u = 0.0f;
        tr.vel_v = 0.0f;
        tr.filter_init = false;
        tr.hist_count = 0;
        tr.hist_head = 0;
        tr.peak_down_vel = 0.0f;
        tr.peak_down_acc = 0.0f;
        tr.peak_brake_acc = 0.0f;
        tr.low_posture_sec = 0.0f;
        tr.fall_reason = FallReason::kNone;
        // Prolonged missing echo must report UNKNOWN, never fabricate UPRIGHT recovery
        tr.fall_state = FallState::kUnknown;
        if (tr.miss_frames > cfg_.max_miss_frames) {
            tr.active = false;
        }
    }

    // 3d. Spawn new tracks from unmatched candidates
    for (int i = 0; i < cand_count; ++i) {
        if (cand_slots[i] || !upright_geometry(candidates[i])) continue;
        int free_slot = -1;
        for (int t = 0; t < kMaxTracks; ++t) {
            if (!tracks_[t].active) {
                free_slot = t;
                break;
            }
        }
        if (free_slot < 0) break;
        Track& tr = tracks_[free_slot];
        tr = Track{};
        tr.active = true;
        tr.id = next_track_id_++;
        tr.fall_state = FallState::kUnknown;
        tr.fall_reason = FallReason::kNone;
        update_track_from_candidate(tr, candidates[i], dt);
        cand_slots[i] = static_cast<uint8_t>(free_slot + 1);
    }

    // Stage 4: Only matched locked tracks and short moving hypotheses own coverage.
    for (int i = 0; i < cand_count; ++i) {
        const int slot = cand_slots[i] - 1;
        if (slot < 0 || tracks_[slot].locked_human) continue;
        const Candidate& cand = candidates[i];
        if (cand.motion_points < 4 && (cand.retain_track_slot != slot || cand.owned_points < 4)) {
            cand_slots[i] = 0;
        }
    }
    update_background(cand_slots);

    // Stage 5: Export active tracks snapshot
    int out_n = 0;
    for (int t = 0; t < kMaxTracks; ++t) {
        const Track& tr = tracks_[t];
        if (!tr.active) continue;
        TrackSnapshot& s = out.tracks[out_n++];
        s.track_id = tr.id;
        s.track_slot = t;
        s.locked_human = tr.locked_human;
        s.measured_this_frame = tr.measured_this_frame;
        s.point_count = tr.measured_this_frame ? tr.point_count : 0;
        s.age_frames = tr.age_frames;
        s.miss_frames = tr.miss_frames;
        s.box_r0 = tr.box_r0;
        s.box_c0 = tr.box_c0;
        s.box_r1 = tr.box_r1;
        s.box_c1 = tr.box_c1;
        s.center = tr.center;
        s.range_m = tr.range_m;
        s.h_p05 = tr.h_p05;
        s.h_p50 = tr.h_p50;
        s.h_p95 = tr.h_p95;
        s.height_m = tr.height_m;
        s.horiz_span_m = tr.horiz_span_m;
        s.aspect = tr.aspect;
        s.baseline_ready = tr.baseline_ready;
        s.baseline_top_h = tr.baseline_top_h;
        s.baseline_height = tr.baseline_height;
        s.drop_top_m = tr.drop_top_m;
        s.vel_top_mps = tr.f_top_v;
        s.acc_top_mps2 = tr.f_top_a;
        s.peak_down_vel_mps = tr.peak_down_vel;
        s.peak_down_acc_mps2 = tr.peak_down_acc;
        s.peak_brake_acc_mps2 = tr.peak_brake_acc;
        s.horiz_speed_mps = std::sqrt(tr.vel_u * tr.vel_u + tr.vel_v * tr.vel_v);
        const float du = tr.cu - tr.start_cu;
        const float dv = tr.cv - tr.start_cv;
        s.net_disp_m = std::sqrt(du * du + dv * dv);
        s.low_posture_sec = tr.low_posture_sec;
        s.still_sec = tr.still_sec;
        s.fall_state = tr.fall_state;
        s.fall_reason = tr.fall_reason;
    }
    out.track_count = out_n;
    frame_index_++;
}

}  // namespace human_s3
