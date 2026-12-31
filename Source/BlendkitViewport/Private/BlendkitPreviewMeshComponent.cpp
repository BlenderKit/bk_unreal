#include "BlendkitPreviewMeshComponent.h"

#include "DynamicMeshBuilder.h"
#include "Engine/Engine.h"
#include "Engine/World.h"
#include "Materials/Material.h"
#include "Materials/MaterialRenderProxy.h"
#include "PrimitiveSceneProxy.h"
#include "PrimitiveViewRelevance.h"
#include "SceneManagement.h"
#include "UObject/Package.h"
#include "UObject/StrongObjectPtr.h"

namespace
{
	/** Brightness at the bottom of the proxor; the top is 1. Same value as in the Blender add-on. */
	constexpr float GradientLow = 0.35f;

	/** Seconds without a Show or Move after which the preview goes away, e.g. when the cursor left the
	 * viewport. Much longer than a frame, so a slow one does not blink. */
	constexpr float KeepAlive = 0.4f;

	TStrongObjectPtr<UBlendkitPreviewMeshComponent> GPreview;

	UMaterialInterface* GetPreviewMaterial()
	{
		return GEngine ? GEngine->VertexColorViewModeMaterial_ColorOnly : nullptr;
	}

	class FPreviewMeshProxy final : public FPrimitiveSceneProxy
	{
	public:
		FPreviewMeshProxy(const UPrimitiveComponent* Component, UMaterialInterface* InMaterial, const TArray<FVector3f>& Positions, const TArray<FColor>& Colors, const TArray<FBlendkitPreviewLine>& InLines)
			: FPrimitiveSceneProxy(Component)
			, Material(InMaterial)
			, MaterialRelevance(InMaterial->GetRelevance_Concurrent(GetScene().GetShaderPlatform()))
			, Lines(InLines)
		{
			Vertices.Reserve(Positions.Num());
			Indices.Reserve(Positions.Num());
			for (int32 Index = 0; Index < Positions.Num(); ++Index)
			{
				Vertices.Emplace(Positions[Index], FVector2f::ZeroVector, Colors[Index]);
				Indices.Add(Index);
			}
		}

		virtual SIZE_T GetTypeHash() const override
		{
			static size_t UniquePointer;
			return reinterpret_cast<SIZE_T>(&UniquePointer);
		}

		virtual void GetDynamicMeshElements(const TArray<const FSceneView*>& Views, const FSceneViewFamily& ViewFamily, uint32 VisibilityMap, FMeshElementCollector& Collector) const override
		{
			// The previous position gives the moving preview motion vectors; without them temporal
			// anti-aliasing smears it.
			FMatrix PreviousLocalToWorld = GetLocalToWorld();
			bool bHasPrecomputedVolumetricLightmap = false;
			int32 SingleCaptureIndex = 0;
			bool bOutputVelocity = false;
			GetScene().GetPrimitiveUniformShaderParameters_RenderThread(GetPrimitiveSceneInfo(), bHasPrecomputedVolumetricLightmap, PreviousLocalToWorld, SingleCaptureIndex, bOutputVelocity);

			FDynamicMeshBuilderSettings Settings;
			Settings.CastShadow = false;
			Settings.bDisableBackfaceCulling = true;
			Settings.bReceivesDecals = false;
			for (int32 ViewIndex = 0; ViewIndex < Views.Num(); ++ViewIndex)
			{
				if (!(VisibilityMap & (1 << ViewIndex)))
				{
					continue;
				}
				if (Vertices.Num() > 0)
				{
					FDynamicMeshBuilder Builder(Views[ViewIndex]->GetFeatureLevel());
					Builder.AddVertices(Vertices);
					Builder.AddTriangles(Indices);
					Builder.GetMesh(GetLocalToWorld(), PreviousLocalToWorld, Material->GetRenderProxy(), SDPG_World, Settings, nullptr, ViewIndex, Collector);
				}
				FPrimitiveDrawInterface* PDI = Collector.GetPDI(ViewIndex);
				for (const FBlendkitPreviewLine& Line : Lines)
				{
					PDI->DrawLine(GetLocalToWorld().TransformPosition(Line.Start), GetLocalToWorld().TransformPosition(Line.End), Line.Color, SDPG_World, Line.Width, 0.0f, /*bScreenSpace=*/true);
				}
			}
		}

		virtual FPrimitiveViewRelevance GetViewRelevance(const FSceneView* View) const override
		{
			FPrimitiveViewRelevance Result;
			Result.bDrawRelevance = IsShown(View);
			Result.bDynamicRelevance = true;
			Result.bRenderInMainPass = ShouldRenderInMainPass();
			MaterialRelevance.SetPrimitiveViewRelevance(Result);
			Result.bVelocityRelevance = DrawsVelocity() && Result.bOpaque && Result.bRenderInMainPass;
			return Result;
		}

		virtual uint32 GetMemoryFootprint() const override
		{
			return sizeof(*this) + FPrimitiveSceneProxy::GetAllocatedSize() + Vertices.GetAllocatedSize() + Indices.GetAllocatedSize() + Lines.GetAllocatedSize();
		}

	private:
		UMaterialInterface* Material;
		FMaterialRelevance MaterialRelevance;
		TArray<FDynamicMeshVertex> Vertices;
		TArray<uint32> Indices;
		TArray<FBlendkitPreviewLine> Lines;
	};
}

UBlendkitPreviewMeshComponent::UBlendkitPreviewMeshComponent()
{
	PrimaryComponentTick.bCanEverTick = true;
	SetMobility(EComponentMobility::Movable);
	bTickInEditor = true;
	bSelectable = false;
	bReceivesDecals = false;
	bVisibleInRayTracing = false;
	bAffectDynamicIndirectLighting = false;
	bAffectDistanceFieldLighting = false;
	SetCastShadow(false);
	SetCollisionEnabled(ECollisionEnabled::NoCollision);
	SetGenerateOverlapEvents(false);
}

bool UBlendkitPreviewMeshComponent::Move(UWorld* World, const FTransform& Transform)
{
	if (World == nullptr || !GPreview.IsValid() || GPreview->GetWorld() != World)
	{
		return false;
	}
	GPreview->RemainingTime = KeepAlive;
	GPreview->SetWorldTransform(Transform);
	return true;
}

void UBlendkitPreviewMeshComponent::Show(UWorld* World, const TArray<FVector>& Verts, const FLinearColor& Color, float BottomZ, float TopZ, const TArray<FBlendkitPreviewLine>& Lines, const FTransform& Transform)
{
	const int32 NumVerts = Verts.Num() - Verts.Num() % 3;
	if (World == nullptr || (NumVerts <= 0 && Lines.IsEmpty()))
	{
		Hide();
		return;
	}
	if (GPreview.IsValid() && GPreview->GetWorld() != World)
	{
		Hide();
	}
	if (!GPreview.IsValid())
	{
		// The component is not owned by the world, so it has to go before its world does.
		static const FDelegateHandle WorldCleanup = FWorldDelegates::OnWorldCleanup.AddLambda([](UWorld* CleanedWorld, bool, bool)
		{
			if (GPreview.IsValid() && GPreview->GetWorld() == CleanedWorld)
			{
				Hide();
			}
		});
		GPreview.Reset(NewObject<UBlendkitPreviewMeshComponent>(GetTransientPackage(), NAME_None, RF_Transient));
		GPreview->RegisterComponentWithWorld(World);
	}

	UBlendkitPreviewMeshComponent& Preview = *GPreview;
	const float Range = FMath::Max(TopZ - BottomZ, UE_KINDA_SMALL_NUMBER);
	Preview.Positions.Reset(NumVerts);
	Preview.Colors.Reset(NumVerts);
	Preview.LocalBox.Init();
	for (int32 Index = 0; Index < NumVerts; ++Index)
	{
		const float Height = FMath::Clamp((static_cast<float>(Verts[Index].Z) - BottomZ) / Range, 0.0f, 1.0f);
		FLinearColor Shade = Color * FMath::Lerp(GradientLow, 1.0f, Height);
		Shade.A = 1.0f;
		Preview.Positions.Add(FVector3f(Verts[Index]));
		Preview.Colors.Add(Shade.ToFColor(false));
		Preview.LocalBox += Verts[Index];
	}
	Preview.Lines = Lines;
	for (const FBlendkitPreviewLine& Line : Lines)
	{
		Preview.LocalBox += Line.Start;
		Preview.LocalBox += Line.End;
	}
	Preview.RemainingTime = KeepAlive;
	Preview.SetWorldTransform(Transform);
	Preview.UpdateBounds();
	Preview.MarkRenderStateDirty();
}

void UBlendkitPreviewMeshComponent::Hide()
{
	if (GPreview.IsValid())
	{
		GPreview->DestroyComponent();
		GPreview.Reset();
	}
}

FPrimitiveSceneProxy* UBlendkitPreviewMeshComponent::CreateSceneProxy()
{
	UMaterialInterface* Material = GetPreviewMaterial();
	return Material && (Positions.Num() > 0 || Lines.Num() > 0) ? new FPreviewMeshProxy(this, Material, Positions, Colors, Lines) : nullptr;
}

FBoxSphereBounds UBlendkitPreviewMeshComponent::CalcBounds(const FTransform& LocalToWorld) const
{
	return FBoxSphereBounds(LocalBox.IsValid ? LocalBox : FBox(FVector::ZeroVector, FVector::ZeroVector)).TransformBy(LocalToWorld);
}

void UBlendkitPreviewMeshComponent::TickComponent(float DeltaTime, ELevelTick TickType, FActorComponentTickFunction* ThisTickFunction)
{
	Super::TickComponent(DeltaTime, TickType, ThisTickFunction);
	RemainingTime -= DeltaTime;
	if (RemainingTime <= 0.0f)
	{
		Hide();
	}
}

void UBlendkitPreviewMeshComponent::GetUsedMaterials(TArray<UMaterialInterface*>& OutMaterials, bool bGetDebugMaterials) const
{
	if (UMaterialInterface* Material = GetPreviewMaterial())
	{
		OutMaterials.Add(Material);
	}
}
