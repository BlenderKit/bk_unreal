// Exact-mouse-ray helper for the level editor viewport.
//
// Unreal's editor Python API has no public "mouse position in the active
// level viewport" call. This tiny Blueprint Function Library fills that one
// gap using the same code path Unreal's own gizmos/click-select use
// (FEditorViewportClient::CalcSceneView + FSceneView::DeprojectFVector2D), so
// it is exact across DPI, zoom, and ortho/perspective viewports - unlike the
// OS-cursor + assumed-FOV approximation used when this module isn't built
// (see bk_unreal/core/viewport_ue.py).
#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "BlendkitViewportLibrary.generated.h"

class UTextureCube;
class UPrimitiveComponent;
class UMaterialInterface;

UCLASS()
class UBlendkitViewportLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/** Import a 2:1 equirectangular HDR/EXR image as a long-lat environment texture. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Import")
	static UTextureCube* ImportHdriCubemap(const FString& Filename, const FString& PackageName);

	/** Fills bValid + RayStart/RayEnd from the mouse position over the active
	 * level editor viewport, in world space. bValid is false if there is no
	 * active/hovered level viewport (e.g. focus is elsewhere).
	 *
	 * All three are out-params (no return value): Unreal's Python binding is
	 * ambiguous when a UFUNCTION mixes a bool return value with out-ref params
	 * (observed dropping the bool and returning only the 2 refs), so this
	 * avoids that entirely and always hands back a 3-tuple to Python. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void GetMouseWorldRay(bool& bValid, FVector& RayStart, FVector& RayEnd);

	/** Trace the active editor world against common placeable object types.
	 * Returns explicit out values because FHitResult is opaque in Unreal Python. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void TracePlacementRay(const FVector& RayStart, const FVector& RayEnd, bool& bHit, FVector& HitLocation, FVector& HitNormal);

	/** Trace for a material drop target: the primitive component under the ray and
	 * the material slot hit (complex collision + face index). MaterialIndex is -1
	 * when the slot cannot be resolved (e.g. simple collision only); Component is
	 * null when nothing that can hold materials was hit. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void TraceMaterialTarget(const FVector& RayStart, const FVector& RayEnd, bool& bHit, FVector& HitLocation, FVector& HitNormal, UPrimitiveComponent*& Component, int32& MaterialIndex);

	/** Assign Material to one slot of Component (all slots when SlotIndex < 0) inside an undoable transaction. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Import")
	static void AssignMaterialToComponent(UPrimitiveComponent* Component, UMaterialInterface* Material, int32 SlotIndex, bool& bAssigned);

	/** Fills bValid + OutUnitsPerPixel with how many world (cm) units one
	 * screen pixel covers at WorldLocation, in the viewport currently under
	 * the mouse cursor. Multiply a desired pixel width by this to get a
	 * world-space thickness that reads as constant-width on screen
	 * regardless of camera distance/zoom/FOV (debug-draw line thickness is
	 * otherwise in world units and becomes invisible at typical scene
	 * distances). bValid is false if there is no active/hovered level
	 * viewport. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void GetWorldUnitsPerPixel(bool& bValid, const FVector& WorldLocation, float& OutUnitsPerPixel);

	/** Shows the drag-to-place preview, replacing the previous one: a solid,
	 * unlit triangle-soup mesh (each consecutive triple of Verts is one
	 * triangle) and lines (pairs of LinePoints, with one color and width in
	 * screen pixels per pair), all in local space. Color darkens from TopZ to
	 * BottomZ. The engine's ``::DrawDebugMesh`` is not used because it is
	 * always translucent, which shows overlapping parts as patches. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void ShowPlacementPreview(UObject* WorldContextObject, const TArray<FVector>& Verts, const FLinearColor& Color, float BottomZ, float TopZ, const TArray<FVector>& LinePoints, const TArray<FLinearColor>& LineColors, const TArray<float>& LineWidths, const FVector& Location, const FVector& AxisX, const FVector& AxisY, const FVector& AxisZ);

	/** Moves the preview and keeps it visible. bMoved is false when there is
	 * none (anymore), so ShowPlacementPreview is needed. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void MovePlacementPreview(UObject* WorldContextObject, const FVector& Location, const FVector& AxisX, const FVector& AxisY, const FVector& AxisZ, bool& bMoved);

	/** Removes the preview. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void HidePlacementPreview();

	/** Draws (or hides, if bEnabled is false) a single screen-space text label
	 * anchored to WorldLocation, every viewport render. Unlike
	 * ``unreal.SystemLibrary.draw_debug_string`` (which requires a
	 * PlayerController/HUD and is therefore a no-op in the plain, non-PIE
	 * level editor viewport - see DrawDebugHelpers.cpp), this hooks
	 * ``UDebugDrawService`` directly, which the editor viewport DOES invoke
	 * every frame regardless of Play state. Call every tick with the latest
	 * text/location; state is a single overwritten slot, not a queue. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void DrawDebugTextWorld(bool bEnabled, const FVector& WorldLocation, const FString& Text, const FLinearColor& Color);

	/** Forces every level viewport to Realtime (or releases that override)
	 * for the duration of a drag-to-place session.
	 *
	 * Debug lines/meshes (``draw_debug_line`` etc.) expire against
	 * ``World->GetTimeSeconds()``, which keeps advancing even while a
	 * viewport is NOT set to Realtime (a non-realtime viewport only
	 * re-renders when something invalidates it, e.g. mouse input) - if that
	 * viewport goes a beat without redrawing, the short-lived preview lines
	 * expire before it ever gets around to drawing them, while the
	 * persistent text from DrawDebugTextWorld (no time-based expiry) still
	 * shows on whatever infrequent redraw does happen. This is why the bbox/
	 * proxor could intermittently vanish while the label stayed visible.
	 * Call with true at drag start, false at drag end/cancel. */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static void SetPlacementRealtimeOverride(bool bEnabled);

	/** Seconds between the two most recent *actual* level-viewport renders.
	 *
	 * Debug lines/meshes expire against world time, so their lifetime must
	 * exceed the real render interval or they vanish before the viewport ever
	 * draws them. Slate post-tick fires faster than the level viewport
	 * actually re-renders (especially while the cursor is over another panel),
	 * so Python cannot derive this by timing its own tick callbacks - it must
	 * read the true frame delta, measured here inside the per-render
	 * ``UDebugDrawService`` callback. Returns 0 until at least two renders have
	 * happened (callers should fall back to a fixed lifetime then). */
	UFUNCTION(BlueprintCallable, Category = "Blendkit|Viewport")
	static float GetLastRenderDelta();
};
