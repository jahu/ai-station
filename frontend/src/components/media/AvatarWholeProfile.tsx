import { useQuery } from "@tanstack/react-query";
import { Sparkles, ShieldCheck, Clock3 } from "lucide-react";
import { api } from "../../api";
import "./AvatarWholeProfile.css";

export const WHOLE_AVATAR_PROFILE = "sonic_whole_768_v1" as const;
export const FAST_AVATAR_PROFILE = "sonic_fast_768_v1" as const;
export const QUALITY_AVATAR_PROFILE = "wan_s2v_quality_v1" as const;
export const Q4_AVATAR_PROFILE = "wan_s2v_q4_k_v1" as const;
export const FLASH_AVATAR_PROFILE = "flashhead_lite_v1" as const;
export type AvatarGenerationProfile =
  | typeof FLASH_AVATAR_PROFILE
  | typeof Q4_AVATAR_PROFILE
  | typeof QUALITY_AVATAR_PROFILE
  | typeof WHOLE_AVATAR_PROFILE
  | typeof FAST_AVATAR_PROFILE;
type WholeCapabilities = {
  available: boolean;
  backend?: string;
  quality?: WholeCapabilities;
  q4?: WholeCapabilities;
  flashhead?: WholeCapabilities;
  recipe?: { id: string };
  fast_recipe?: { id: string };
  readiness?: "disabled" | "checking" | "unavailable" | "ready";
  reason?: string;
  detected_gpu_count?: number;
  configuration_source?: "managed" | "configured";
  eligible_gpu_indices?: number[];
};

export function useWholeAvatarCapabilities(enabled = true, modelId = "") {
  return useQuery({
    queryKey: modelId
      ? ["whole-avatar-capabilities", modelId]
      : ["whole-avatar-capabilities"],
    enabled,
    queryFn: async (): Promise<WholeCapabilities> => {
      const result = await api<WholeCapabilities | undefined>(
        modelId
          ? `/avatars/models/${encodeURIComponent(modelId)}/capabilities`
          : "/avatars/whole-capabilities",
      );
      // Older native installations retain their explicit Echo availability.
      return result?.backend === "sonic"
        ? result
        : { available: false, readiness: "disabled" };
    },
    refetchInterval: (query) =>
      query.state.data?.readiness === "checking" ||
      query.state.data?.quality?.readiness === "checking" ||
      query.state.data?.q4?.readiness === "checking"
        ? 2000
        : false,
  });
}

export default function AvatarWholeProfile({
  checking = false,
  fast = false,
  quality = false,
  q4 = false,
  flash = false,
}: {
  checking?: boolean;
  fast?: boolean;
  quality?: boolean;
  q4?: boolean;
  flash?: boolean;
}) {
  if (flash)
    return (
      <section
        className="avatar-whole-profile"
        aria-label="FlashHead Lite rendering"
      >
        <div className="avatar-whole-heading">
          <span className="avatar-whole-icon">
            <Sparkles size={19} />
          </span>
          <div>
            <strong>Quick close-up</strong>
            <span>FlashHead Lite · Local · 4 steps</span>
          </div>
          <span className="avatar-whole-tag">512 × 512</span>
        </div>
        <p>
          Uses the same model as Talk. Choose a clear portrait of one person.
          The camera crops to a square around the face.
        </p>
        <div className="avatar-whole-facts">
          <span>
            <ShieldCheck size={14} /> MP4 · 25 fps
          </span>
          <span>Up to 60 seconds · one GPU</span>
        </div>
        <p className="avatar-whole-time">
          <Clock3 size={14} />{" "}
          {checking
            ? "Checking the installed model files…"
            : "Model loading takes a moment. The time estimate updates during rendering."}
        </p>
      </section>
    );
  return (
    <section
      className="avatar-whole-profile"
      aria-label="High-detail avatar quality"
    >
      <div className="avatar-whole-heading">
        <span className="avatar-whole-icon">
          <Sparkles size={19} />
        </span>
        <div>
          <strong>
            {quality
              ? "Expressive portrait"
              : fast
                ? "Fast portrait"
                : "Stable detail"}
          </strong>
          <span>
            {quality
              ? q4
                ? "Wan 2.2 S2V · Q4_K · 20 steps"
                : "Wan 2.2 S2V · Local · 20 steps"
              : `Sonic · Local · ${fast ? 12 : 25} steps`}
          </span>
        </div>
        <span className="avatar-whole-tag">Up to 768 px</span>
      </div>
      <p>
        {quality
          ? q4
            ? "Smaller weights for a single GPU. Uses the same 20 steps as Quality. Check facial details and lip sync before publishing."
            : "Natural head and hand movement with continuous decoding and exposure correction. Check gestures and lip sync before publishing."
          : "The entire recording is animated together for consistent facial details and natural movement."}
      </p>
      <div className="avatar-whole-facts">
        <span>
          <ShieldCheck size={14} /> Portrait proportions preserved
        </span>
        <span>{quality ? 16 : 25} fps · full speech</span>
      </div>
      <p className="avatar-whole-time">
        <Clock3 size={14} />{" "}
        {checking
          ? "Checking the installed model files…"
          : quality
            ? "Uses one GPU. Rendering a short clip can take hours. The time estimate updates as frames are generated."
            : fast
              ? "Uses fewer rendering steps and GPU frame interpolation. Check fine details around the mouth."
              : "Detailed local rendering can take hours. Your progress is saved while you use other workspaces."}
      </p>
    </section>
  );
}
