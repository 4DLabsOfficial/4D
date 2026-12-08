# Indoor Phone-Video SfM Acceptance and Open Work

Goal:improve continuous/cross-room indoor video such as300. Startup,registration
counts,one metric,or passing tests do not replace3D quality. Production stays
unchanged until approved. Updated2026-11-14 09:30CST;running experiments are not
accepted results.

## Required Evidence and Status

| Requirement | Evidence/status |
| --- | --- |
| Traceable mature algorithm | Pinned0.8tag/native source SHA and itemized Nerfstudio settings available |
| Correct images/order/timeline | Best-N indices,video/per-image SHA,official mapping,PTS;300input/full653s trajectory and all three downloads checked |
| All selected views participate | DB/extraction/commands;three0.8cold tests,fullHLOC/global complete;current367seed extends across all1200 via mapper |
| Local and distant revisits can match | Verified edges/components;0.8sequential+vocabulary;HLOC keeps verified named candidates plus original-order neighbors,8290 pairs rematched/verified |
| No forced completeness | Keep submaps/failures;0.8gates unchanged;HLOC official validation max20000/minratio.1 and mapper defaults,not claimed identical to SIFT |
| Cross-room geometry | Coverage/gaps/trajectory/covisibility/intrinsics/independent observations;guided3001120/1200 still wrong locally;independent features confirm real errors |
| Actual quality improvement | Same input15K/1M,free PLY/full MP4/common views;three postprocessing comparisons complete with small gains/regressions;HLOC/global new errors,not trained/adopted;seed extension unfinished |
| Explainable time/resources | Stage wall/waits/reuse and actualCPU/GPU;NS300native27m41,guided31m47;auxiliary query map6m06 excludes originalSfM;HLOC stages separately recorded |
| Failures do not masquerade as running | Bounded fatal exit/child cleanup/logs without killing healthy quiet processes;threads8/32/-1 and negative tests verified;new1200run passed |
| Generality | Short room/other cross-room videos;0.8on307/309 and postprocessing complete but not adopted;newseed first300 still needs cross-video regression |
| Isolation/reproducibility | Independent branch/runtime/source identity;170focused tests;not deployed/no App changes,not production/product acceptance |

## Information SfM Cannot Invent

Blank walls,reflections,repeated textures,pure rotation,and insufficient real
overlap/parallax may lack recoverable geometry. Never loosen RANSAC,force merges,
or train wrong poses just for100%registration. Identify missing intervals/causes,
then separately evaluate capture,selection,retrieval,mapping.

## Optimization Order

1.Finish full incremental mapping and locate missing/wrong links,bad intrinsics,
and BA regression.
2.Read-only graph/pose diagnostics on identical input;do not hide errors by
automatic camera deletion.
3.Only if near candidates crowd out loops,compare official distant-loop filters;
do not confine loops to a temporal window.
4.If features/matches remain limiting,evaluate Nerfstudio optional HLOC,without
calling it default or guaranteed better.
5.Verify other real indoor videos;retain production if experimental quality fails.

## Guided Comparison Finished,Not Adopted (2026-11-14)

Same1200images,only FeatureMatching.guided_matching=1 added,with old gates,
no extra source frames/no auto-camera deletion.nerfstudio080-guided keeps
15K/1M/1920/mapper settings and parallel baseline artifacts.1120/1200 improves
some local regions but floors/furniture still misalign;official recommendations
are not proof repeated-texture problems are solved.
Some repeated-floor frames differ90/180degrees across estimates despite over
1000observations/low reprojection error. Simple observation/error thresholds are
not verified solutions. Old-model disagreement is not ground-truth localization.

## HLOC Comparisons and Current Seed Extension

KLT diagnostics corrected OpenCV/COLMAP half-pixel/resize issues but still have
false tracks;do not delete cameras from optical flow alone.Independent official
SP+LG checks on300/307/309 find some KLT anomalies unsupported by SIFT/SP,but
300around602/631seconds has cross-feature contradictory observations. Auxiliary
SP map/query fixes303/631,not602,and regresses634;not adopted as postprocessing.

Full officialHLOC SP+LG,two-view verification,and incremental mapper rerun on
same1200RGB imported no old features/match rows/intrinsics/poses/points,only named
candidate pairs. Inspired by optional Nerfstudio HLOC,but not its default
NetVLAD/SuperGlue;weights private research only.1193/1200 adds severe607s error;
officialglobal1195/1200 adds far-away cameras. Neither adopted or trained merely
for high registration.

Current experiment keeps original largest367seed,same1200RGB/fullmatchDB,and
uses official mapper extension,not just image_registrator plus triangulation.
Finaltri/BA match control;do not simultaneously change networks,camera model,
or frame count. Read-only review covers old/new views with SP observations
independent of this SIFT solve. Missing evidence is unknown. Only promising
geometry proceeds to same-budget Brush/full video/cross-video validation.
