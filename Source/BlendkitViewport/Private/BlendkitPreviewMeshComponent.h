// Solid, unlit preview (proxor mesh and its lines) shown during drag-to-place.
//
// The engine's debug mesh (::DrawDebugMesh) always uses a translucent material
// that never hides what is behind it, so overlapping parts of a proxor show up
// as patches. This component draws the same triangles with an opaque
// vertex-colour material instead. It is moved, not rebuilt, while the cursor
// moves, and stays until it is hidden, so an uneven frame rate cannot make it
// flicker.
#pragma once

#include "CoreMinimal.h"
#include "Components/PrimitiveComponent.h"
#include "BlendkitPreviewMeshComponent.generated.h"

/** One line of the preview, in local space; Width is in screen pixels. */
struct FBlendkitPreviewLine
{
	FVector Start;
	FVector End;
	FLinearColor Color;
	float Width;
};

UCLASS(Transient, NotBlueprintable)
class UBlendkitPreviewMeshComponent : public UPrimitiveComponent
{
	GENERATED_BODY()

public:
	UBlendkitPreviewMeshComponent();

	/** Show Verts (three per triangle) and Lines, both in local space, replacing the previous preview.
	 * Color darkens from TopZ down to BottomZ, so the shape stays readable without lighting. */
	static void Show(UWorld* World, const TArray<FVector>& Verts, const FLinearColor& Color, float BottomZ, float TopZ, const TArray<FBlendkitPreviewLine>& Lines, const FTransform& Transform);

	/** Move the preview and keep it alive. False when World has none, so it has to be shown first. */
	static bool Move(UWorld* World, const FTransform& Transform);

	/** Remove the preview, if there is one. */
	static void Hide();

	virtual FPrimitiveSceneProxy* CreateSceneProxy() override;
	virtual FBoxSphereBounds CalcBounds(const FTransform& LocalToWorld) const override;
	virtual void TickComponent(float DeltaTime, ELevelTick TickType, FActorComponentTickFunction* ThisTickFunction) override;
	virtual void GetUsedMaterials(TArray<UMaterialInterface*>& OutMaterials, bool bGetDebugMaterials = false) const override;

private:
	TArray<FVector3f> Positions;
	TArray<FColor> Colors;
	TArray<FBlendkitPreviewLine> Lines;
	FBox LocalBox = FBox(ForceInit);
	float RemainingTime = 0.0f;
};
